"""Exporter safety tests use deliberately SYNTHETIC, nonfunctional credentials."""
from collections import Counter
import contextlib
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tools import export_evidence as exporter


def encode(value):
    return (json.dumps(value, sort_keys=True, indent=2) + '\n').encode('utf-8')


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def snapshot(root):
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_ino)
            for p in root.rglob('*') if p.is_file() and not p.is_symlink()}


class ExporterTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='.test-export-', dir=Path(__file__).parent)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.destination = self.root / 'export'

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    def save_manifest(self, manifest):
        raw = encode(manifest)
        self.write(self.destination / 'provenance/export-manifest.json', raw)
        self.write(self.destination / 'provenance/export-manifest.sha256',
                   (digest(raw) + '  export-manifest.json\n').encode())

    def portable_fixture(self):
        # Nothing at this historical source location exists or is needed.
        files = {'evidence/runs/SYNTHETIC-run/accounting.json':
                 encode({'instance_id': 'SYNTHETIC-task', 'cost_usd': None}),
                 'implementation/SYNTHETIC-source.py': b'# SYNTHETIC archived text; never executed\n',
                 'provenance/source-provenance.json':
                 encode({'source_base': str(self.root / 'SYNTHETIC-nonexistent-source')})}
        rows = []
        for name, raw in files.items():
            self.write(self.destination / name, raw)
            rows.append({'destination': name, 'export_sha256': digest(raw),
                         'export_bytes': len(raw), 'redactions': {}})
        manifest = {'schema': 1, 'files': rows, 'summary': {'export_files': len(rows)}}
        self.save_manifest(manifest)
        return manifest

    def invoke(self, args):
        with contextlib.redirect_stdout(io.StringIO()) as stdout, \
                contextlib.redirect_stderr(io.StringIO()) as stderr:
            code = exporter.main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def test_json_and_jsonl_redact_sensitive_values_and_hidden_fields_not_keys(self):
        raw = {'instance_id': 'SYNTHETIC-task', 'problem_statement': 'SYNTHETIC public problem',
               'patch': 'SYNTHETIC GOLD BODY', 'test_patch': 'SYNTHETIC TEST BODY',
               'FAIL_TO_PASS': ['SYNTHETIC-test'],
               'model_patch': 'SYNTHETIC solver patch must remain',
               'nested': [{'api_key': 'SYNTHETIC_API_VALUE_NOT_A_CREDENTIAL',
                           'access_token': 'SYNTHETIC_ACCESS_VALUE_NOT_A_CREDENTIAL',
                           'client_secret': 'SYNTHETIC_SECRET_VALUE_NOT_A_CREDENTIAL',
                           'ordinary': 'SYNTHETIC ordinary value'}]}
        for suffix in ('.json', '.jsonl'):
            with self.subTest(suffix=suffix):
                serialized = encode(raw) if suffix == '.json' else (json.dumps(raw) + '\n').encode()
                data, counts = exporter.transform(serialized, Path('SYNTHETIC' + suffix), 'solver_evidence')
                clean = json.loads(data)
                self.assertEqual(set(clean), set(raw))
                for key in ('patch', 'test_patch', 'FAIL_TO_PASS'):
                    self.assertEqual(clean[key], exporter.MARKER)
                self.assertEqual(clean['model_patch'], raw['model_patch'])
                self.assertEqual(clean['problem_statement'], raw['problem_statement'])
                self.assertEqual(clean['nested'][0]['ordinary'], 'SYNTHETIC ordinary value')
                for key in ('api_key', 'access_token', 'client_secret'):
                    self.assertEqual(clean['nested'][0][key], exporter.MARKER)
                self.assertEqual(counts['gold_or_test_body_field'], 3)
                self.assertEqual(counts['sensitive_json_value'], 3)
                again, second_counts = exporter.transform(data, Path('SYNTHETIC' + suffix), 'solver_evidence')
                self.assertEqual(again, data)
                self.assertEqual(second_counts, {})

    def test_credential_regex_redacts_only_explicitly_synthetic_literal_values(self):
        values = [
            'sk-' + 'SYNTHETIC_NOT_A_REAL_KEY_123456',
            'sk-proj-' + 'SYNTHETIC_NOT_A_REAL_KEY_123456',
            'sk-ant-' + 'SYNTHETIC_NOT_A_REAL_KEY_123456',
            'AIza' + 'SYNTHETIC_NOT_A_REAL_KEY_123456789012345',
            'ghp_' + 'SYNTHETIC_NOT_A_REAL_KEY_123456',
            'github_pat_' + 'SYNTHETIC_NOT_A_REAL_KEY_123456',
            'AKIA' + 'SYNTHETICNOTREAL',
        ]
        for value in values:
            with self.subTest(prefix=value[:4]):
                self.assertIsNotNone(exporter.LITERAL_KEYS.fullmatch(value))
                counts = Counter()
                self.assertEqual(exporter.text_scrub('value=' + value, counts),
                                 'value=' + exporter.MARKER)
                self.assertEqual(counts['literal_credential'], 1)
        cases = [
            ('Bearer SYNTHETIC_NOT_A_TOKEN_123456', 'bearer_credential'),
            ('api_key = "SYNTHETIC_NOT_A_KEY"', 'sensitive_literal_assignment'),
            ('export SYNTHETIC_API_KEY=SYNTHETIC_NOT_A_KEY', 'sensitive_unquoted_assignment'),
            ('-----BEGIN PRIVATE KEY-----\nSYNTHETIC_NOT_KEY_MATERIAL\n-----END PRIVATE KEY-----',
             'private_key_block'),
        ]
        for text, category in cases:
            with self.subTest(category=category):
                counts = Counter()
                clean = exporter.text_scrub(text, counts)
                self.assertIn(exporter.MARKER, clean)
                self.assertNotIn('SYNTHETIC_NOT_', clean)
                self.assertEqual(counts[category], 1)

    def test_placeholder_values_and_public_usage_metadata_are_preserved(self):
        value = {'api_key': '${SYNTHETIC_API_KEY}', 'password': '[REDACTED:EXPORT]',
                 'nested': {'authorization': '<SYNTHETIC_FROM_ENV>'},
                 'prompt_tokens': 123, 'cached_tokens': None, 'reasoning_tokens': 0,
                 'model_patch': 'SYNTHETIC solver patch'}
        counts = Counter()
        self.assertEqual(exporter.sanitize_json(value, counts), value)
        self.assertEqual(sum(counts.values()), 0)
        for text in ('api_key = "os.environ.get(\'SYNTHETIC_API_KEY\')"',
                     'export SYNTHETIC_API_KEY=${SYNTHETIC_API_KEY}'):
            self.assertEqual(exporter.text_scrub(text, counts), text)
        self.assertEqual(sum(counts.values()), 0)

    def test_grader_logs_keep_status_not_generated_test_or_patch_bodies(self):
        raw = ('2026-01-01 01:02:03,123 - Evaluation completed\n'
               '2026-01-01 01:02:03,124 - Applying test patch\n'
               '--- SYNTHETIC hidden file\n'
               '+SYNTHETIC_HIDDEN_TEST_BODY\n'
               '    SYNTHETIC_HIDDEN_CONTINUATION\n').encode()
        clean, counts = exporter.transform(raw, Path('SYNTHETIC-grader.log'), 'grader')
        self.assertIn(b'Evaluation completed', clean)
        self.assertNotIn(b'SYNTHETIC_HIDDEN', clean)
        self.assertNotIn(b'Applying test patch', clean)
        self.assertEqual(counts['grader_log_body_line_omitted'], 4)

    def test_transform_fails_closed_on_binary_nul_or_malformed_json(self):
        for raw, name in ((b'\xff', 'SYNTHETIC.log'),
                          (b'SYNTHETIC\x00text', 'SYNTHETIC.txt'),
                          (b'{invalid', 'SYNTHETIC.json'),
                          (b'{}\n{invalid\n', 'SYNTHETIC.jsonl')):
            with self.subTest(name=name), self.assertRaises(exporter.ExportError):
                exporter.transform(raw, Path(name), 'solver_evidence')

    def test_relative_paths_refuse_absolute_empty_and_parent_traversal(self):
        for name in ('/SYNTHETIC/absolute', '../SYNTHETIC',
                     'evidence/../../SYNTHETIC', '', '.'):
            with self.subTest(name=name), self.assertRaises(exporter.ExportError):
                exporter.relative(name)
        self.assertEqual(str(exporter.relative('evidence/runs/SYNTHETIC.json')),
                         'evidence/runs/SYNTHETIC.json')

    def test_unknown_existing_owned_file_refused_before_discovery_or_overwrite(self):
        source = self.root / 'source'
        mini = self.root / 'mini'
        source.mkdir()
        mini.mkdir()
        self.write(self.destination / 'evidence/SYNTHETIC-unknown.txt', b'SYNTHETIC preserve me')
        before = snapshot(self.root)
        with patch.object(exporter, 'discover') as discover, \
                patch.object(exporter, 'git_head') as git:
            code, _, stderr = self.invoke(['--source-base', str(source), '--mini-source', str(mini),
                                           '--destination', str(self.destination)])
        self.assertEqual(code, 2)
        self.assertIn('unknown files are never overwritten', stderr)
        discover.assert_not_called()
        git.assert_not_called()
        self.assertEqual(snapshot(self.root), before)

    def test_symlink_leaf_ancestor_owned_tree_and_untracked_export_are_refused(self):
        target = self.root / 'target'
        target.mkdir()
        self.write(target / 'SYNTHETIC.txt', b'SYNTHETIC never follow')
        leaf = self.root / 'leaf.txt'
        leaf.symlink_to(target / 'SYNTHETIC.txt')
        directory = self.root / 'directory-link'
        directory.symlink_to(target, target_is_directory=True)
        for path in (leaf, directory / 'SYNTHETIC.txt'):
            with self.subTest(path=path.name), self.assertRaises(exporter.ExportError):
                exporter.regular_read(path)
        source = self.root / 'source'
        mini = self.root / 'mini'
        source.mkdir()
        mini.mkdir()
        self.destination.mkdir()
        (self.destination / 'evidence').symlink_to(target, target_is_directory=True)
        before = snapshot(self.root)
        code, _, stderr = self.invoke(['--source-base', str(source), '--mini-source', str(mini),
                                       '--destination', str(self.destination)])
        self.assertEqual(code, 2)
        self.assertIn('symlink owned tree refused', stderr)
        self.assertEqual(snapshot(self.root), before)
        (self.destination / 'evidence').unlink()
        self.portable_fixture()
        (self.destination / 'evidence/SYNTHETIC-link').symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(exporter.ExportError, 'symlink'):
            exporter.verify(self.destination)

    def test_verify_is_source_independent_readonly_and_default_rerun_never_exports(self):
        self.portable_fixture()
        before = snapshot(self.root)
        self.assertFalse((self.root / 'SYNTHETIC-nonexistent-source').exists())
        with patch.object(exporter, 'DEFAULT_SOURCE', self.root / 'SYNTHETIC-no-source'), \
                patch.object(exporter, 'discover') as discover, \
                patch.object(exporter, 'git_head') as git, \
                patch.object(Path, 'write_text', side_effect=AssertionError('verify must not write')), \
                patch.object(Path, 'write_bytes', side_effect=AssertionError('verify must not write')), \
                patch.object(Path, 'mkdir', side_effect=AssertionError('verify must not mkdir')):
            for extra in (['--verify'], []):
                with self.subTest(extra=extra):
                    code, stdout, stderr = self.invoke(['--destination', str(self.destination), *extra])
                    self.assertEqual(code, 0, stderr)
                    result = json.loads(stdout)
                    self.assertTrue(result['verified'])
                    self.assertEqual(result['files'], 5)
                    self.assertIn('not frozen-bundle execution', result['claim'])
        discover.assert_not_called()
        git.assert_not_called()
        self.assertEqual(snapshot(self.root), before)

    def test_verify_rejects_hash_size_manifest_paths_duplicates_and_unknown_files(self):
        manifest = self.portable_fixture()
        artifact = self.destination / manifest['files'][0]['destination']
        original = artifact.read_bytes()
        mutations = ('content', 'size', 'manifest-checksum', 'duplicate',
                     'traversal', 'absolute', 'unknown-file', 'summary')
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                current = json.loads(json.dumps(manifest))
                artifact.write_bytes(original)
                extra = self.destination / 'evidence/SYNTHETIC-untracked.txt'
                if extra.exists():
                    extra.unlink()
                if mutation == 'content':
                    artifact.write_bytes(original.replace(b'null', b'0.00'))
                elif mutation == 'size':
                    artifact.write_bytes(original + b' ')
                elif mutation == 'duplicate':
                    current['files'].append(dict(current['files'][0]))
                    current['summary']['export_files'] += 1
                elif mutation == 'traversal':
                    current['files'][0]['destination'] = 'evidence/../../SYNTHETIC-outside'
                elif mutation == 'absolute':
                    current['files'][0]['destination'] = str(self.root / 'SYNTHETIC-outside')
                elif mutation == 'unknown-file':
                    self.write(extra, b'SYNTHETIC untracked')
                elif mutation == 'summary':
                    current['summary']['export_files'] += 1
                self.save_manifest(current)
                if mutation == 'manifest-checksum':
                    with (self.destination / 'provenance/export-manifest.json').open('ab') as stream:
                        stream.write(b' ')
                before = snapshot(self.root)
                code, _, stderr = self.invoke(['--verify', '--destination', str(self.destination)])
                self.assertEqual(code, 2)
                self.assertFalse(json.loads(stderr)['export_complete'])
                self.assertEqual(snapshot(self.root), before)


if __name__ == '__main__':
    unittest.main()
