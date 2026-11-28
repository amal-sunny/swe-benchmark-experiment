"""Offline LaTeX regressions; real CSV reconstruction, fake TeX engine only.

No TeX installation, provider, grading, network, credentials, Docker or Git.
Every publication/compile test uses a disposable workspace, never real reports.
"""
import contextlib
import csv
from decimal import Decimal
import io
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from study.accounting import EvidenceError
from study.output import csv_text
from tools import render_latex as latex


def snapshot(root):
    return {str(p.relative_to(root)): (p.lstat().st_mtime_ns, p.lstat().st_ino,
                                      p.read_bytes() if p.is_file() else None)
            for p in root.rglob('*')}


def input_metadata():
    return {str(p): (p.stat().st_size, p.stat().st_mtime_ns, p.stat().st_ino)
            for name in ('evidence', 'provenance', 'results')
            for p in (REPO / name).rglob('*') if p.is_file()}


def read_tables():
    return tuple(list(csv.DictReader(io.StringIO((REPO / 'results' / name).read_text(encoding='utf-8'))))
                 for name in ('policies.csv', 'budget_policies.csv'))


class LatexRealEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        before = input_metadata()
        with patch.object(Path, 'write_text', side_effect=AssertionError('reconstruction wrote text')), \
                patch.object(Path, 'write_bytes', side_effect=AssertionError('reconstruction wrote bytes')):
            cls.tables = latex.verified_rows()
            cls.points, cls.summary = latex.selected_rows(*cls.tables)
            cls.content = dict(zip(latex.ARTIFACTS, (latex.figure_fragment(cls.points),
                                                    latex.table_fragment(cls.summary))))
        if input_metadata() != before:
            raise AssertionError('canonical reconstruction modified evidence/provenance/results')

    def test_real_csvs_match_canonical_in_memory_reconstruction(self):
        self.assertEqual(self.tables, read_tables())
        self.assertEqual(set(self.content), {'budget_curves.tex', 'summary_rows.tex'})
        self.assertEqual(self.content['budget_curves.tex'], latex.figure_fragment(self.points))
        self.assertEqual(self.content['summary_rows.tex'], latex.table_fragment(self.summary))

    def test_generated_fragments_match_canonical_render_in_readonly_check_mode(self):
        with patch.object(latex, 'verified_rows', return_value=self.tables), \
                patch.object(Path, 'write_text', side_effect=AssertionError('--check wrote text')), \
                patch.object(Path, 'write_bytes', side_effect=AssertionError('--check wrote bytes')), \
                patch.object(latex.subprocess, 'run', side_effect=AssertionError('--check invoked TeX')), \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(latex.main(['--check']), 0)
        self.assertIn('LaTeX compilation NOT checked; no PDF inspected', stdout.getvalue())

    def test_table_exact_prices_calls_and_outcomes_include_labeled_modeled_scenario(self):
        expected = [('0.88503415', 556, 5), ('1.20039221', 396, 9),
                    ('1.28979864', 739, 6), ('1.27899000', 739, 6)]
        lines = [s for s in self.content['summary_rows.tex'].splitlines() if not s.startswith('%')]
        self.assertEqual(len(lines), 4)
        for line, (cost, calls, resolved) in zip(lines, expected):
            self.assertTrue(line.endswith(f' & {cost} & {calls} & {resolved}/10 ' + r'\\'))
            self.assertEqual(len(line.split(' & ')), 4)
        self.assertIn('modeled cache', lines[-1])
        self.assertIn('not an additional execution', self.content['summary_rows.tex'])
        self.assertEqual(Decimal(self.summary[2]['plot_cost_usd']) -
                         Decimal(self.summary[3]['plot_cost_usd']), Decimal('0.01080864'))

    def test_full_pipeline_table_does_not_use_738_call_shared_cap100_row(self):
        self.assertEqual(self.points['high_fresh_repair', 100]['logical_model_calls'], '738')
        self.assertEqual(self.summary[2]['logical_model_calls'], '739')
        self.assertNotIn('1.28755817', self.content['summary_rows.tex'])
        self.assertNotIn('1.27674953', self.content['summary_rows.tex'])

    def test_cost_and_cap_panels_keep_all_seven_exact_points_per_policy(self):
        plots = re.findall(r'\\addplot\[([^\]]+)\] coordinates \{(.*?)\};',
                           self.content['budget_curves.tex'], flags=re.S)
        self.assertEqual(len(plots), 6)
        for index, (_, text) in enumerate(plots):
            policy = latex.POLICIES[index % 3]
            rows = re.findall(r'\(([^,]+),(\d+)\) % (\w+); B=(\d+)', text)
            self.assertEqual(len(rows), 7)
            for (x, y, actual_policy, cap), budget in zip(rows, (20, 30, 50, 75, 100, 130, 160)):
                row = self.points[policy, budget]
                self.assertEqual((actual_policy, cap, y), (policy, str(budget), row['resolved']))
                expected_x = format(Decimal(row['plot_cost_usd']), '.8f') if index < 3 else cap
                self.assertEqual(x, expected_x)
        # High's final four samples are deliberately co-located, not collapsed.
        self.assertEqual(plots[1][1].count('(1.20039221,9)'), 4)
        self.assertNotIn('hypothetical_cache', self.content['budget_curves.tex'])
        self.assertNotIn('const plot', self.content['budget_curves.tex'])
        self.assertNotIn('smooth', self.content['budget_curves.tex'])

    def test_all_six_series_and_shared_legend_use_matching_dotted_straight_guides(self):
        figure = self.content['budget_curves.tex']
        styles = re.findall(r'\\addplot\[([^\]]+)\] coordinates', figure)
        legends = re.findall(r'\\draw\[([^\]]+)\] plot\[mark indices=\{2\}\] '
                             r'coordinates \{([^}]+)\};', figure)
        self.assertEqual(len(styles), 6)
        self.assertEqual(len(legends), 3)
        for index, style in enumerate(styles):
            with self.subTest(series=index):
                for option in ('sharp plot', 'dotted', 'thick'):
                    self.assertIn(option, style.split(','))
                legend_style, coordinates = legends[index % 3]
                self.assertEqual(legend_style, style)
                # A real connecting segment with one central marker, not a marks-only swatch.
                self.assertEqual(coordinates, '(0,0) (0.3,0) (0.6,0)')
        self.assertNotIn('only marks', figure)
        self.assertNotIn('smooth', figure)
        self.assertIn('% Dotted straight connections are visual guides, '
                      'not new observations or estimated performance.', figure)
        self.assertIn('markers are discrete samples', figure)

    def test_visible_filled_diamond_is_distinct_from_circle_and_square_in_both_panels_and_legend(self):
        figure = self.content['budget_curves.tex']
        styles = re.findall(r'\\(?:addplot|draw)\[([^\]]+)\]', figure)
        expected = (('blue!75!black', '*'), ('red!75!black', 'square*'),
                    ('green!45!black', 'diamond*'))
        self.assertEqual(len(styles), 9)  # Six series plus three shared-legend swatches.
        for index, style in enumerate(styles):
            with self.subTest(series_or_legend=index):
                color, marker = expected[index % 3]
                options = style.split(',')
                self.assertIn(f'color={color}', options)
                self.assertIn(f'mark={marker}', options)
                self.assertIn('mark size=3pt', options)
                # Dotted guides must not make the filled marker outlines dotted as well.
                self.assertIn('mark options={solid}', options)
        self.assertNotIn('triangle', figure)

    def test_fragment_layout_legends_and_fonts_remain_readable_vector_only(self):
        figure = self.content['budget_curves.tex']
        self.assertEqual(figure.count(r'\begin{minipage}[t]{0.48\linewidth}'), 2)
        self.assertEqual(figure.count(r'\begin{tikzpicture}'), 2)
        self.assertEqual(figure.count(r'\end{tikzpicture}'), 2)
        self.assertEqual(figure.count('height=52mm'), 2)
        self.assertEqual(figure.count('ymin=0,ymax=10'), 2)
        self.assertIn('xmin=0.2,xmax=1.4', figure)
        self.assertIn('xmin=10,xmax=170', figure)
        self.assertIn('xtick={20,30,50,75,100,130,160}', figure)
        self.assertIn('Per-task total query cap', figure)
        self.assertIn('Cohort cost (USD; 10 tasks)', figure)
        self.assertIn(r'font=\small', figure)
        self.assertEqual(len({v[0] for v in latex.STYLES.values()}), 3)
        self.assertEqual(len({v[1] for v in latex.STYLES.values()}), 3)
        for _, _, label in latex.STYLES.values():
            self.assertIn(label, figure)
        for forbidden in (r'\begin{figure}', r'\caption', r'\includegraphics', 'externalize',
                          'shell-escape', r'\tiny', r'\scriptsize', 'http'):
            self.assertNotIn(forbidden, figure)

    def test_mutated_missing_duplicate_and_wrong_cohort_semantics_are_rejected(self):
        policies, budgets = self.tables
        mutations = []
        mutations.append((policies, budgets[:-1]))
        mutations.append((policies, budgets + [dict(budgets[-1])]))
        for field, value in (('denominator', '9'), ('resolved', '11'),
                             ('plot_cost_usd', 'NaN'), ('plot_cost_usd', '1.5'),
                             ('logical_model_calls', '0'), ('unknown_response_costs', '1')):
            changed = [dict(r) for r in budgets]
            next(r for r in changed if r['view'] == 'recorded_prefix')[field] = value
            mutations.append((policies, changed))
        changed = [dict(r) for r in policies]
        next(r for r in changed if (r['view'], r['policy']) ==
             ('hypothetical_cache', 'high_fresh_repair'))['resolved'] = '7'
        mutations.append((changed, budgets))
        changed = [dict(r) for r in policies]
        next(r for r in changed if (r['view'], r['policy']) ==
             ('normalized100', 'high_fresh_repair'))['logical_model_calls'] = '738'
        mutations.append((changed, budgets))
        for index, tables in enumerate(mutations):
            with self.subTest(index=index), self.assertRaises(EvidenceError):
                latex.selected_rows(*tables)


class LatexWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='.test-latex-', dir=REPO / 'tests')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.addCleanup(patch.stopall)
        patch.object(latex, 'REPO', self.root).start()
        (self.root / 'report' / 'figures').mkdir(parents=True)
        (self.root / 'results').mkdir()
        (self.root / 'evidence').mkdir()
        (self.root / 'provenance').mkdir()
        self.content = {name: f'% SYNTHETIC {name}\n' for name in latex.ARTIFACTS}
        self.tables = read_tables()
        for name, rows in zip(('policies.csv', 'budget_policies.csv'), self.tables):
            (self.root / 'results' / name).write_text(csv_text(rows), encoding='utf-8')
        for name, text in self.content.items():
            (self.root / 'report' / 'figures' / name).write_text(text, encoding='utf-8')
        (self.root / 'report' / 'memo.tex').write_text('% SYNTHETIC trusted memo\n', encoding='utf-8')
        self.old_pdf = self.root / 'report' / 'memo.pdf'
        self.old_pdf.write_bytes(b'SYNTHETIC legacy PDF: never read or overwrite')
        self.output_pdf = self.root / 'report' / 'memo-latex.pdf'
        self.output_pdf.write_bytes(b'SYNTHETIC prior successful LaTeX build')

    def run_main(self, args):
        with contextlib.redirect_stdout(io.StringIO()) as stdout, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            status = latex.main(args)
        return status, stdout.getvalue(), stderr.getvalue()

    def test_default_generation_writes_only_two_fixed_owned_paths(self):
        before = snapshot(self.root)
        expected = {name: text + '% new\n' for name, text in self.content.items()}
        with patch.object(latex, 'render_fragments', return_value=expected), \
                patch.object(latex, 'compile_memo') as compile_memo, \
                patch.object(latex.shutil, 'which', side_effect=AssertionError('default searched for TeX')):
            status, stdout, stderr = self.run_main([])
        self.assertEqual((status, stderr), (0, ''))
        self.assertIn('LaTeX NOT compiled', stdout)
        compile_memo.assert_not_called()
        after = snapshot(self.root)
        changed = {name for name in before if before[name] != after[name]}
        # Directory mtimes change when staging directories are created/removed.
        self.assertEqual(changed - {'report', 'report/figures'},
                         {'report/figures/' + name for name in latex.ARTIFACTS})
        self.assertEqual(set(before), set(after))

    def test_check_matching_stale_missing_and_crlf_is_readonly_and_never_reads_pdf(self):
        target = self.root / 'report' / 'figures' / latex.ARTIFACTS[0]
        for state in ('matching', 'stale', 'crlf', 'missing'):
            target.write_bytes(self.content[latex.ARTIFACTS[0]].encode())
            if state == 'stale':
                target.write_bytes(b'% SYNTHETIC stale\n')
            elif state == 'crlf':
                target.write_bytes(target.read_bytes().replace(b'\n', b'\r\n'))
            elif state == 'missing':
                target.unlink()
            before = snapshot(self.root)
            original_read = Path.read_bytes

            def guarded_read(path):
                if path.suffix == '.pdf':
                    raise AssertionError('--check inspected a PDF')
                return original_read(path)

            with self.subTest(state=state), \
                    patch.object(latex, 'render_fragments', return_value=self.content), \
                    patch.object(latex, 'publish_fragments', side_effect=AssertionError('--check published')), \
                    patch.object(latex, 'compile_memo', side_effect=AssertionError('--check compiled')), \
                    patch.object(latex.shutil, 'which', side_effect=AssertionError('--check searched for TeX')), \
                    patch.object(Path, 'read_bytes', guarded_read), \
                    patch.object(Path, 'write_text', side_effect=AssertionError('--check wrote')), \
                    patch.object(Path, 'write_bytes', side_effect=AssertionError('--check wrote')), \
                    patch.object(latex.tempfile, 'TemporaryDirectory', side_effect=AssertionError('--check staged')):
                status, stdout, stderr = self.run_main(['--check'])
            self.assertEqual(status, int(state != 'matching'))
            self.assertEqual(snapshot(self.root), before)
            if state == 'matching':
                self.assertIn('LaTeX compilation NOT checked; no PDF inspected', stdout)
            else:
                self.assertIn('Missing/stale LaTeX fragments', stderr)

    def test_verified_rows_invokes_canonical_functions_without_disabling_expected_checks(self):
        # The real reconstruction is exercised once above. Fixture checks test binding.
        with patch.object(latex, 'build_analysis', return_value=({}, [], self.tables[0])) as base, \
                patch.object(latex, 'build_budget_analysis', return_value=({}, [], self.tables[1])) as budget:
            self.assertEqual(latex.verified_rows(), self.tables)
        base.assert_called_once_with(self.root / 'evidence')
        budget.assert_called_once_with(self.root / 'evidence')

    def test_either_modified_csv_is_rejected_before_any_fragment_write(self):
        for name in ('policies.csv', 'budget_policies.csv'):
            path = self.root / 'results' / name
            original = path.read_bytes()
            path.write_bytes(original + b'\n')
            before = snapshot(self.root)
            with self.subTest(name=name), \
                    patch.object(latex, 'build_analysis', return_value=({}, [], self.tables[0])), \
                    patch.object(latex, 'build_budget_analysis', return_value=({}, [], self.tables[1])):
                status, _, stderr = self.run_main([])
            self.assertEqual(status, 1)
            self.assertIn('Unverified/stale results/' + name, stderr)
            self.assertEqual(snapshot(self.root), before)
            path.write_bytes(original)

    def test_symlink_input_files_and_directories_rejected_before_reconstruction(self):
        for relative in ('results/policies.csv', 'results/budget_policies.csv',
                         'results', 'evidence', 'provenance'):
            path = self.root / relative
            real = path.with_name(path.name + '-real')
            path.rename(real)
            path.symlink_to(real, target_is_directory=real.is_dir())
            before = snapshot(self.root)
            with self.subTest(relative=relative), \
                    patch.object(latex, 'build_analysis', side_effect=AssertionError('followed input link')):
                status, _, stderr = self.run_main(['--check'])
            self.assertEqual(status, 1)
            self.assertIn('Symlink', stderr)
            self.assertEqual(snapshot(self.root), before)
            path.unlink()
            real.rename(path)
        link = self.root / 'evidence' / 'nested-input-link'
        link.symlink_to(self.root / 'results' / 'policies.csv')
        with patch.object(latex, 'build_analysis', side_effect=AssertionError('followed nested link')):
            status, _, stderr = self.run_main(['--check'])
        self.assertEqual(status, 1)
        self.assertIn('Symlink input refused', stderr)

    def test_output_symlinks_files_parents_and_hardlinks_refused_before_render(self):
        for relative in ('report/figures/budget_curves.tex', 'report/figures/summary_rows.tex',
                         'report/figures', 'report'):
            path = self.root / relative
            real = path.with_name(path.name + '-real')
            path.rename(real)
            path.symlink_to(real, target_is_directory=real.is_dir())
            before = snapshot(self.root)
            with self.subTest(relative=relative), \
                    patch.object(latex, 'render_fragments', side_effect=AssertionError('rendered unsafe destination')):
                status, _, stderr = self.run_main([])
            self.assertEqual(status, 1)
            self.assertIn('Symlink', stderr)
            self.assertEqual(snapshot(self.root), before)
            path.unlink()
            real.rename(path)
        destination = self.root / 'report' / 'figures' / latex.ARTIFACTS[0]
        destination.unlink()
        destination.hardlink_to(self.root / 'results' / 'policies.csv')
        with patch.object(latex, 'render_fragments', side_effect=AssertionError('rendered hardlink')):
            status, _, stderr = self.run_main([])
        self.assertEqual(status, 1)
        self.assertIn('Hardlinked output refused', stderr)

    def test_nonregular_fragment_destination_and_input_are_rejected(self):
        for relative in ('report/figures/summary_rows.tex', 'results/policies.csv'):
            path = self.root / relative
            raw = path.read_bytes()
            path.unlink()
            path.mkdir()
            with self.subTest(relative=relative):
                status, _, stderr = self.run_main(['--check'])
            self.assertEqual(status, 1)
            self.assertIn('Nonregular file refused', stderr)
            path.rmdir()
            path.write_bytes(raw)

    def test_cli_disallows_arbitrary_input_output_and_check_compile_combination(self):
        for args in (['--output', str(self.root / 'evidence')], ['--evidence', str(self.root)],
                     ['--check', '--compile']):
            with self.subTest(args=args), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit) as raised:
                latex.main(args)
            self.assertEqual(raised.exception.code, 2)

    def test_missing_compiler_is_actionable_readonly_and_no_compiled_pdf_claim(self):
        before = snapshot(self.root)
        with patch.object(latex.shutil, 'which', return_value=None) as which, \
                patch.object(latex, 'render_fragments', side_effect=AssertionError('missing compiler rendered')):
            status, stdout, stderr = self.run_main(['--compile'])
        which.assert_called_once_with('pdflatex')
        self.assertEqual((status, stdout), (1, ''))
        self.assertIn('No pdflatex compiler found in PATH', stderr)
        self.assertIn('pgfplots/TikZ', stderr)
        self.assertIn('rerun with --compile', stderr)
        self.assertIn('No LaTeX PDF was produced', stderr)
        self.assertEqual(snapshot(self.root), before)

    def fake_engine(self, *, log='Output written on memo.pdf (3 pages, 1234 bytes).',
                    pdf='%PDF-1.5\nSYNTHETIC fake-engine output\n', fail_pass=0, omit=''):
        engine = self.root / 'synthetic-pdflatex'
        calls = self.root / 'fake-engine-calls.json'
        # This is a local trusted fixture, not an installed or real TeX executable.
        script = f'''#!{sys.executable}
import json
from pathlib import Path
import sys
calls = Path({str(calls)!r})
rows = json.loads(calls.read_text()) if calls.exists() else []
rows.append({{'argv': sys.argv[1:], 'cwd': str(Path.cwd())}})
calls.write_text(json.dumps(rows))
if len(rows) == {fail_pass!r}:
    print('SYNTHETIC TeX failure')
    raise SystemExit(1)
build = Path(next(a.split('=', 1)[1] for a in sys.argv if a.startswith('-output-directory=')))
if {omit!r} != 'log':
    (build / 'memo.log').write_text({log!r})
if {omit!r} != 'pdf':
    (build / 'memo.pdf').write_bytes({pdf.encode()!r})
'''
        engine.write_text(script, encoding='utf-8')
        engine.chmod(0o700)
        return engine, calls

    def test_fake_engine_two_pass_flags_cwd_temp_build_and_publish_after_validation(self):
        engine, calls = self.fake_engine(log='Output written on /a/path/that/may/wrap/\n'
                                            'memo.pdf (3 pages, 1234 bytes).')
        legacy = self.old_pdf.read_bytes()
        with patch.object(latex.shutil, 'which', return_value=str(engine)), \
                patch.object(latex, 'render_fragments', return_value=self.content):
            status, stdout, stderr = self.run_main(['--compile'])
        self.assertEqual((status, stderr), (0, ''))
        self.assertIn('Compiled LaTeX in two passes: 3 pages', stdout)
        self.assertEqual(self.old_pdf.read_bytes(), legacy)
        self.assertTrue(self.output_pdf.read_bytes().startswith(b'%PDF-'))
        records = json.loads(calls.read_text())
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0], records[1])
        args = records[0]['argv']
        self.assertEqual(args[:3], ['-no-shell-escape', '-halt-on-error', '-interaction=nonstopmode'])
        self.assertEqual(args[-1], 'memo.tex')
        self.assertEqual(records[0]['cwd'], str(self.root / 'report'))
        build = Path(args[3].split('=', 1)[1])
        self.assertEqual(build.parent, self.root / 'report')
        self.assertTrue(build.name.startswith('.latex-build-'))
        self.assertFalse(build.exists())

    def assert_compile_failure_preserves_pdfs(self, **engine_options):
        engine, calls = self.fake_engine(**engine_options)
        original = self.output_pdf.read_bytes()
        legacy = self.old_pdf.read_bytes()
        with patch.object(latex.shutil, 'which', return_value=str(engine)), \
                patch.object(latex, 'render_fragments', return_value=self.content):
            status, _, stderr = self.run_main(['--compile'])
        self.assertEqual(status, 1)
        self.assertEqual(self.output_pdf.read_bytes(), original)
        self.assertEqual(self.old_pdf.read_bytes(), legacy)
        self.assertFalse(list((self.root / 'report').glob('.latex-build-*')))
        calls.unlink(missing_ok=True)
        return stderr

    def test_fake_engine_failure_on_either_pass_preserves_existing_pdfs(self):
        for number in (1, 2):
            with self.subTest(number=number):
                stderr = self.assert_compile_failure_preserves_pdfs(fail_pass=number)
                self.assertIn(f'pdflatex pass {number} failed', stderr)

    def test_fake_engine_rejects_four_pages_zero_missing_or_ambiguous_page_counts(self):
        for log in ('Output written on memo.pdf (4 pages, 99 bytes).',
                    'Output written on memo.pdf (0 pages, 99 bytes).', 'No output PDF file produced.',
                    'Output written on one.pdf (2 pages, 99 bytes).\n'
                    'Output written on two.pdf (3 pages, 99 bytes).'):
            with self.subTest(log=log):
                stderr = self.assert_compile_failure_preserves_pdfs(log=log)
                self.assertIn('at most 3 pages', stderr)

    def test_fake_engine_rejects_overfull_horizontal_and_vertical_boxes(self):
        for box in ('hbox', 'vbox'):
            with self.subTest(box=box):
                stderr = self.assert_compile_failure_preserves_pdfs(
                    log=f'Overfull \\{box} (1.0pt too wide)\n'
                        'Output written on memo.pdf (3 pages, 99 bytes).')
                self.assertIn('Overfull hbox/vbox', stderr)

    def test_fake_engine_rejects_missing_log_missing_pdf_or_invalid_pdf(self):
        for options in ({'omit': 'log'}, {'omit': 'pdf'}, {'pdf': 'SYNTHETIC not PDF'}):
            with self.subTest(options=options):
                self.assert_compile_failure_preserves_pdfs(**options)

    def test_compile_accepts_one_or_two_pages_but_never_more_than_three(self):
        for pages in (1, 2):
            engine, calls = self.fake_engine(log=f'Output written on memo.pdf ({pages} '
                                                 f'{"page" if pages == 1 else "pages"}, 99 bytes).')
            with self.subTest(pages=pages):
                actual_pages, destination = latex.compile_memo(str(engine))
                self.assertEqual(actual_pages, pages)
                self.assertEqual(destination, self.output_pdf)
            calls.unlink()

    def test_timeout_is_bounded_and_preserves_both_pdfs_and_cleans_staging(self):
        import subprocess
        original = self.output_pdf.read_bytes()
        legacy = self.old_pdf.read_bytes()
        with patch.object(latex.shutil, 'which', return_value='/SYNTHETIC/pdflatex'), \
                patch.object(latex, 'render_fragments', return_value=self.content), \
                patch.object(latex.subprocess, 'run', side_effect=subprocess.TimeoutExpired('SYNTHETIC', 30)) as run:
            status, _, stderr = self.run_main(['--compile'])
        self.assertEqual(status, 1)
        self.assertIn('timed out', stderr)
        self.assertEqual(run.call_args.kwargs['timeout'], 30)
        self.assertEqual(self.output_pdf.read_bytes(), original)
        self.assertEqual(self.old_pdf.read_bytes(), legacy)
        self.assertFalse(list((self.root / 'report').glob('.latex-build-*')))

    def test_compile_rejects_missing_source_symlinked_source_and_symlinked_output(self):
        engine, calls = self.fake_engine()
        source = self.root / 'report' / 'memo.tex'
        source.unlink()
        with self.assertRaisesRegex(EvidenceError, 'Missing report/memo.tex'):
            latex.compile_memo(str(engine))
        source.symlink_to(self.old_pdf)
        with self.assertRaisesRegex(EvidenceError, 'Symlink'):
            latex.compile_memo(str(engine))
        source.unlink()
        source.write_text('% SYNTHETIC', encoding='utf-8')
        self.output_pdf.unlink()
        self.output_pdf.symlink_to(self.old_pdf)
        with self.assertRaisesRegex(EvidenceError, 'Symlink'):
            latex.compile_memo(str(engine))
        self.assertFalse(calls.exists())


if __name__ == '__main__':
    unittest.main()
