"""Publication and command-line checks with no writes to existing results."""
import contextlib
import csv
from decimal import Decimal as D
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from study.accounting import EvidenceError
from study.analysis import VIEWS
from study.output import ARTIFACTS, csv_text, render_results
from tools import analyze


def synthetic_analysis():
    policies = []
    for view in VIEWS:
        common = {'view': view, 'label': 'SYNTHETIC <label> & text',
                  'configuration': 'SYNTHETIC config\x01 <not XML>',
                  'logical_model_calls': 3, 'phase_groups': 'synthetic-group',
                  'frontier': False, 'plot_cost_usd': D('0.1')}
        policies.append(dict(common, policy='baseline', plotted=True, resolved=5))
        policies.append(dict(common, policy='high_history', plotted=False, resolved=None))
    return ({'known_cost_usd': D('1.2897986399999999'), 'unknown': None},
            [{'instance_id': 'SYNTHETIC-task', 'cost_usd': D('0.1')}], policies)


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_ino)
            for p in root.rglob('*') if p.is_file()}


class OutputTests(unittest.TestCase):
    def test_csv_preserves_unknown_zero_money_and_boolean_semantics(self):
        text = csv_text([{'unknown': None, 'zero': 0, 'cost_usd': D('1.27899000'),
                          'flag': False, 'description': 'SYNTHETIC, "quoted"\nline'}])
        row, = list(csv.DictReader(io.StringIO(text)))
        self.assertEqual(row, {'unknown': '', 'zero': '0', 'cost_usd': '1.27899000',
                               'flag': 'false', 'description': 'SYNTHETIC, "quoted"\nline'})
        for rows in ([], [{'a': 1}, {'b': 2}]):
            with self.subTest(rows=rows), self.assertRaises(EvidenceError):
                csv_text(rows)

    def test_render_results_returns_six_deterministic_valid_text_artifacts(self):
        built = synthetic_analysis()
        with patch('study.output.build_analysis', return_value=built) as build:
            first = render_results('SYNTHETIC-evidence', 'SYNTHETIC-grader', False)
            second = render_results('SYNTHETIC-evidence', 'SYNTHETIC-grader', False)
        build.assert_called_with('SYNTHETIC-evidence', 'SYNTHETIC-grader', False)
        self.assertEqual(build.call_count, 2)
        self.assertEqual(first, second)
        self.assertEqual(set(first), set(ARTIFACTS))
        self.assertTrue(all(isinstance(text, str) for text in first.values()))
        decoded = json.loads(first['accounting.json'])
        self.assertEqual(decoded['known_cost_usd'], 1.28979864)
        self.assertIsNone(decoded['unknown'])
        for view in VIEWS:
            document = ET.fromstring(first[view + '.svg'])
            points = document.findall('.//{http://www.w3.org/2000/svg}g[@role="img"]')
            self.assertEqual(len(points), 1)  # History has no invented point.
            self.assertIn('SYNTHETIC <label> & text', points[0].attrib['aria-label'])
            self.assertNotIn('\x01', first[view + '.svg'])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='.test-output-', dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.content = {name: f'SYNTHETIC {name}\n' for name in ARTIFACTS}
        for name, text in self.content.items():
            (self.root / name).write_text(text, encoding='utf-8')

    def test_analyze_check_and_results_alias_verify_without_publishing(self):
        before = snapshot(self.root)
        with patch.object(analyze, 'render_results', return_value=self.content) as render, \
                patch.object(analyze, 'publish_results') as publish, \
                contextlib.redirect_stdout(io.StringIO()) as stdout:
            status = analyze.main(['--check', '--results', str(self.root),
                                   '--evidence', str(self.root / 'evidence'),
                                   '--grader', str(self.root / 'grader')])
        self.assertEqual(status, 0)
        self.assertIn('Verified 6 offline artifacts', stdout.getvalue())
        render.assert_called_once_with(self.root / 'evidence', self.root / 'grader')
        publish.assert_not_called()
        self.assertEqual(snapshot(self.root), before)

    def test_analyze_check_stale_missing_and_structural_failure_never_write(self):
        (self.root / ARTIFACTS[0]).write_text('SYNTHETIC stale', encoding='utf-8')
        (self.root / ARTIFACTS[1]).unlink()
        before = snapshot(self.root)
        with patch.object(analyze, 'render_results', return_value=self.content), \
                patch.object(analyze, 'publish_results') as publish, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            status = analyze.main(['--check', '--output', str(self.root)])
        self.assertEqual(status, 1)
        self.assertIn('Missing/stale generated results', stderr.getvalue())
        self.assertIn(ARTIFACTS[0], stderr.getvalue())
        self.assertIn(ARTIFACTS[1], stderr.getvalue())
        publish.assert_not_called()
        with patch.object(analyze, 'render_results', side_effect=EvidenceError('SYNTHETIC invalid')), \
                patch.object(analyze, 'publish_results') as publish, \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(analyze.main(['--check', '--output', str(self.root)]), 1)
        publish.assert_not_called()
        self.assertEqual(snapshot(self.root), before)


if __name__ == '__main__':
    unittest.main()
