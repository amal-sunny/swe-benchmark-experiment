"""Fail-closed analysis regressions; all disposable fixtures stay in this repo."""
import contextlib
import copy
import csv
from dataclasses import replace
from decimal import Decimal
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from study.accounting import EvidenceError
from study.analysis import VIEWS, build_analysis
from study.evidence import (
    EvidenceStore, HIGH_EXPORT, HIGH_GRADE, HIGH_HARNESS, MODEL, MODEL_DIR,
    compose_repair_grades, load_high_baseline, load_native_phase, read_performance, sha256,
)
from study.output import (
    ARTIFACTS, immutable_input_roots, publish_results, validate_output, verify_results,
)
from tools import analyze


def snapshot(root):
    """Include directory metadata to catch staging/mkdir side effects on rejection."""
    return {str(p.relative_to(root)): (p.lstat().st_mtime_ns, p.lstat().st_ino,
                                     p.read_bytes() if p.is_file() and not p.is_symlink() else None)
            for p in root.rglob('*')}


class WorkspaceFixture(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='.test-hardening-', dir=REPO / 'tests')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(value)
        path.write_text(text, encoding='utf-8')
        return text


class OutputProtectionTests(WorkspaceFixture):
    def setUp(self):
        super().setUp()
        self.evidence = self.root / 'inputs' / 'evidence'
        self.grader = self.root / 'independent-grader'
        self.historical = self.evidence / 'runs' / 'native' / 'execution-001' / 'task'
        self.historical.mkdir(parents=True)
        self.grader.mkdir()
        self.provenance = self.evidence.parent / 'provenance'
        self.implementation = self.evidence.parent / 'implementation'
        self.provenance.mkdir()
        self.implementation.mkdir()
        self.write_json(self.historical / 'accounting.json', {'historical': True})
        self.roots = immutable_input_roots(self.evidence, self.grader)
        self.content = {name: 'SYNTHETIC ' + name + '\n' for name in ARTIFACTS}

    def assert_rejected_without_writes(self, destination, roots=None):
        before = snapshot(self.root)
        with patch.object(Path, 'mkdir', side_effect=AssertionError('mkdir on rejection')), \
                patch('study.output.os.replace', side_effect=AssertionError('replace on rejection')), \
                self.assertRaisesRegex(EvidenceError, 'protected input tree'):
            publish_results(self.content, destination, protected_roots=self.roots if roots is None else roots)
        self.assertEqual(snapshot(self.root), before)

    def test_direct_writer_protects_repository_inputs_by_default(self):
        for directory in ('evidence', 'provenance', 'implementation'):
            for suffix in ('', 'never-created/child'):
                with self.subTest(directory=directory, suffix=suffix):
                    self.assert_rejected_without_writes(REPO / directory / suffix, roots=())
        self.assertEqual(validate_output(REPO / 'results'), REPO / 'results')

    def test_historical_accounting_and_all_custom_input_trees_are_protected(self):
        self.assertIsInstance(self.roots, frozenset)
        for destination in (self.historical, self.historical / 'new' / 'child',
                            self.evidence, self.grader / 'new' / 'child',
                            self.provenance / 'new', self.implementation / 'legacy' / 'new'):
            with self.subTest(destination=destination):
                self.assert_rejected_without_writes(destination)

    def test_realpaths_cover_output_and_input_symlinks_and_dotdot(self):
        output_alias = self.root / 'output-alias'
        output_alias.symlink_to(self.historical, target_is_directory=True)
        input_alias = self.root / 'input-alias'
        input_alias.symlink_to(self.evidence, target_is_directory=True)
        grader_alias = self.root / 'grader-alias'
        grader_alias.symlink_to(self.grader, target_is_directory=True)
        roots = immutable_input_roots(input_alias, grader_alias)
        for destination in (output_alias, output_alias / 'new' / 'child',
                            self.historical / '..' / 'task' / 'new', self.grader / 'new'):
            with self.subTest(destination=destination):
                self.assert_rejected_without_writes(destination, roots)

    def test_symlinked_run_and_grader_subtrees_remain_immutable(self):
        archive = self.root / 'external-archive'
        archive.mkdir()
        self.write_json(archive / 'accounting.json', {'historical': True})
        (self.evidence / 'runs' / 'linked-run').symlink_to(archive, target_is_directory=True)
        (self.grader / 'linked-grade').symlink_to(archive, target_is_directory=True)
        # Include a cycle so input-tree discovery cannot recurse forever.
        (archive / 'cycle').symlink_to(archive, target_is_directory=True)
        roots = immutable_input_roots(self.evidence, self.grader)
        self.assert_rejected_without_writes(archive, roots)
        self.assert_rejected_without_writes(archive / 'new' / 'child', roots)

    def test_allowed_new_output_is_not_rejected_by_string_prefix(self):
        destination = self.evidence.with_name('evidence-generated') / 'new-output'
        publish_results(self.content, destination, protected_roots=self.roots)
        verify_results(self.content, destination)
        self.assertEqual({p.name for p in destination.iterdir()}, set(ARTIFACTS))
        self.assertFalse(list(destination.parent.glob('.analysis-*')))

    def test_cli_rejects_actual_custom_inputs_before_render_or_publish(self):
        for destination in (self.historical, self.grader / 'new' / 'child',
                            self.provenance / 'new', self.implementation / 'new'):
            with self.subTest(destination=destination):
                before = snapshot(self.root)
                with patch.object(analyze, 'render_results') as render, \
                        patch.object(analyze, 'publish_results') as publish, \
                        contextlib.redirect_stderr(io.StringIO()) as stderr:
                    status = analyze.main(['--evidence', str(self.evidence), '--grader', str(self.grader),
                                           '--output', str(destination)])
                self.assertEqual(status, 1)
                self.assertIn('protected input tree', stderr.getvalue())
                render.assert_not_called()
                publish.assert_not_called()
                self.assertEqual(snapshot(self.root), before)

    def test_cli_allows_new_workspace_and_freezes_custom_roots(self):
        destination = self.root / 'new-workspace' / 'results'
        before = snapshot(self.evidence)
        with patch.object(analyze, 'render_results', return_value=self.content), \
                patch.object(analyze, 'publish_results', wraps=publish_results) as publish, \
                contextlib.redirect_stdout(io.StringIO()):
            status = analyze.main(['--evidence', str(self.evidence), '--grader', str(self.grader),
                                   '--output', str(destination)])
        self.assertEqual(status, 0)
        self.assertEqual(publish.call_args.kwargs['protected_roots'], self.roots)
        verify_results(self.content, destination)
        self.assertEqual(snapshot(self.evidence), before)


class GradeIdentityTests(WorkspaceFixture):
    def setUp(self):
        super().setUp()
        self.grader = self.root / 'grader'
        self.grader.mkdir()
        self.store = EvidenceStore(self.root, self.grader)
        self.task = 'SYNTHETIC-task'
        self.run = 'SYNTHETIC-evaluation'
        self.bundle = self.grader / self.run
        self.report_prefix = (self.bundle / 'evaluation' / 'SYNTHETIC-harness' / 'logs' /
                              'evaluation' / 'SYNTHETIC-harness' / MODEL_DIR / self.task)
        self.prediction = {'instance_id': self.task, 'model_patch': 'SYNTHETIC patch'}
        self.data = {'evaluation': {'run_id': 'SYNTHETIC-harness'}, 'counts': {'resolved': 1},
                     'tasks': [{'instance_id': self.task, 'selected': True, 'grading_status': 'resolved'}]}
        self.manifest = {'selected_ids': [self.task], 'cohort_ids': [self.task], 'files': {}}
        self.csv_rows = [dict(self.data['tasks'][0])]
        self.write_json(self.report_prefix / 'report.json', {self.task: {'resolved': True}})
        (self.report_prefix / 'patch.diff').write_text(self.prediction['model_patch'], encoding='utf-8')

    def save_bundle(self):
        self.bundle.mkdir(parents=True, exist_ok=True)
        predictions = json.dumps(self.prediction) + '\n'
        (self.bundle / 'predictions.jsonl').write_text(predictions, encoding='utf-8')
        self.manifest['files']['predictions.jsonl'] = sha256(predictions)
        manifest = self.write_json(self.bundle / 'manifest.json', self.manifest)
        evaluation = self.write_json(self.bundle / 'evaluation.json', {'run_id': 'SYNTHETIC-harness'})
        self.data.update(manifest_sha256=sha256(manifest), evaluation_sha256=sha256(evaluation))
        self.write_json(self.bundle / 'performance.json', self.data)
        text = io.StringIO(newline='')
        writer = csv.DictWriter(text, fieldnames=['instance_id', 'selected', 'grading_status'])
        writer.writeheader()
        writer.writerows(self.csv_rows)
        (self.bundle / 'performance.csv').write_text(text.getvalue(), encoding='utf-8')

    def test_valid_grades_are_bound_to_exact_grader_patch(self):
        self.save_bundle()
        tasks, _, predictions = read_performance(self.store, self.run)
        self.assertEqual(tasks[self.task]['grading_status'], 'resolved')
        self.assertEqual(predictions[self.task], self.prediction)

    def test_missing_and_mismatched_graded_patch_fail_closed(self):
        self.save_bundle()
        path = self.report_prefix / 'patch.diff'
        path.unlink()
        with self.assertRaisesRegex(EvidenceError, 'Missing/unreadable evidence'):
            read_performance(self.store, self.run)
        path.write_text('DIFFERENT patch', encoding='utf-8')
        with self.assertRaisesRegex(EvidenceError, 'Grader report patch mismatch'):
            read_performance(self.store, self.run)

    def test_duplicate_selected_cohort_json_rows_rejected_even_when_unselected(self):
        original = copy.deepcopy(self.data['tasks'])
        for selected in (True, False):
            with self.subTest(duplicate_selected=selected):
                self.data['tasks'] = original + [dict(original[0], selected=selected)]
                self.save_bundle()
                with self.assertRaisesRegex(EvidenceError, 'Duplicate grader JSON instance ID'):
                    read_performance(self.store, self.run)

    def test_duplicate_selected_cohort_csv_rows_rejected_even_when_unselected(self):
        original = copy.deepcopy(self.csv_rows)
        for selected in (True, False):
            with self.subTest(duplicate_selected=selected):
                self.csv_rows = original + [dict(original[0], selected=selected)]
                self.save_bundle()
                with self.assertRaisesRegex(EvidenceError, 'Duplicate grader CSV instance ID'):
                    read_performance(self.store, self.run)

    def test_duplicate_manifest_selected_or_cohort_ids_rejected(self):
        for key in ('selected_ids', 'cohort_ids'):
            with self.subTest(field=key):
                self.manifest[key].append(self.task)
                self.save_bundle()
                with self.assertRaisesRegex(EvidenceError, 'Duplicate grader manifest'):
                    read_performance(self.store, self.run)
                self.manifest[key].pop()

    def test_duplicate_final_selection_manifest_rows_rejected_before_composition(self):
        manifest = {'final_selection': {'rows': [{'instance_id': self.task}] * 2}}
        with patch('study.evidence.read_performance', return_value=({}, manifest, {})), \
                self.assertRaisesRegex(EvidenceError, 'Duplicate final selection manifest instance ID'):
            compose_repair_grades(self.store, {}, {}, {})


class HighBaselinePatchTests(WorkspaceFixture):
    def setUp(self):
        super().setUp()
        self.task = 'SYNTHETIC-high-task'
        self.grader = self.root / 'grader'
        self.grader.mkdir()
        self.store = EvidenceStore(self.root, self.grader)
        self.patch_text = 'SYNTHETIC high patch'
        trajectory = {'info': {'config': {'model': {'model_name': MODEL,
                      'model_kwargs': {'reasoning_effort': 'high'}}, 'agent': {'step_limit': 100}},
                      'submission': self.patch_text, 'model_stats': {'api_calls': 0},
                      'exit_status': 'Submitted'}, 'messages': []}
        relative = f'a-baseline-high-steps100-001/{self.task}/{self.task}.traj.json'
        raw = self.write_json(self.root / relative, trajectory)
        self.write_json(self.root / HIGH_EXPORT / 'predictions.accounting.json', {
            'model_name_or_path': MODEL, 'logical_model_calls': 0, 'known_cost_subtotal_usd': 0,
            'tasks': {self.task: {'trajectory_sha256': sha256(raw), 'provider_responses': 0,
                                 'logical_model_calls': 0, 'known_cost_subtotal_usd': 0}}})
        (self.root / HIGH_EXPORT / 'predictions.jsonl').write_text(json.dumps({
            'instance_id': self.task, 'model_name_or_path': MODEL, 'model_patch': self.patch_text}) + '\n',
            encoding='utf-8')
        self.grade_root = self.grader / HIGH_GRADE / 'logs' / 'evaluation' / HIGH_HARNESS
        self.report_prefix = self.grade_root / MODEL_DIR / self.task
        self.write_json(self.report_prefix / 'report.json', {self.task: {'resolved': True}})
        self.write_json(self.grade_root / 'results.json', {
            'submitted_ids': [self.task], 'completed_ids': [self.task], 'resolved_ids': [self.task]})

    def test_summary_and_report_alone_do_not_authorize_high_baseline_success(self):
        with self.assertRaisesRegex(EvidenceError, 'Missing/unreadable evidence.*patch.diff'):
            load_high_baseline(self.store, {self.task})

    def test_exact_high_grader_patch_required_and_recorded(self):
        path = self.report_prefix / 'patch.diff'
        path.write_text('DIFFERENT high patch', encoding='utf-8')
        with self.assertRaisesRegex(EvidenceError, 'High grader patch hash mismatch'):
            load_high_baseline(self.store, {self.task})
        path.write_text(self.patch_text, encoding='utf-8')
        _, outcomes, provenance = load_high_baseline(self.store, {self.task})
        self.assertEqual(outcomes, {self.task: 'resolved'})
        self.assertEqual(provenance[self.task], 'exact_prediction_vs_grader_patch_sha256')
        self.assertIn(self.store.link(str(path.relative_to(self.grader)), True), self.store.sources)


class HistoryOutcomeTests(unittest.TestCase):
    def test_all_keep_A_reviews_do_not_imply_a_full_history_policy_outcome(self):
        observed_history = []

        def all_keep_A(store, run, phase, baseline):
            rows = load_native_phase(store, run, phase, baseline)
            if phase == 'review_high_history':
                rows = {i: replace(p, stop_reason='no_candidate_submitted', patch=baseline[i].patch)
                        for i, p in rows.items()}
                observed_history.extend(rows.values())
            return rows

        with patch('study.analysis.load_native_phase', side_effect=all_keep_A):
            accounting, _, policies = build_analysis(REPO / 'evidence')
        self.assertEqual(len(observed_history), 9)
        self.assertTrue(all(p.stop_reason == 'no_candidate_submitted' for p in observed_history))
        self.assertTrue(all(v is None for v in accounting['outcomes']['high_history'].values()))
        for view in VIEWS:
            row, = [p for p in policies if p['view'] == view and p['policy'] == 'high_history']
            self.assertIsNone(row['resolved'])
            self.assertIsNone(row['resolved_rate'])
            self.assertFalse(row['plotted'])
            self.assertFalse(row['frontier'])
            self.assertNotIn('high_history', accounting['frontiers'][view])
        cached, = [p for p in policies if p['view'] == 'hypothetical_cache'
                   and p['policy'] == 'high_fresh_repair']
        self.assertEqual(cached['plot_cost_usd'].quantize(Decimal('.00000001')), Decimal('1.27899000'))


if __name__ == '__main__':
    unittest.main()
