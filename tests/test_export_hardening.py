"""Focused exporter regressions; all credential values here are synthetic."""
from collections import Counter
import ast
import contextlib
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


class RedactionHardeningTests(unittest.TestCase):
    def test_sensitive_keys_redact_whole_values_of_every_json_type(self):
        children = ({'user': 'SYNTHETIC-alice', 'token': 'synthetic-review-secret-12345'},
                    ['SYNTHETIC-secret'], 12345, True, False, None, {}, [], '')
        for suffix in ('.json', '.jsonl'):
            for key in ('credentials', 'credential', 'api_key', 'password', 'token', 'access_token'):
                for child in children:
                    with self.subTest(suffix=suffix, key=key, kind=type(child).__name__):
                        raw = (json.dumps({'nested': [{key: child}], 'prompt_tokens': 101}) + '\n').encode()
                        out, counts = exporter.transform(raw, Path('SYNTHETIC' + suffix), 'solver_evidence')
                        self.assertEqual(json.loads(out)['nested'][0][key], exporter.MARKER)
                        self.assertEqual(counts, {'sensitive_json_value': 1})
                        self.assertEqual(exporter.transform(out, Path('SYNTHETIC' + suffix), 'solver_evidence'),
                                         (out, {}))

    def test_usage_and_cache_metadata_are_not_credential_keys(self):
        value = {'model_usage_completion_tokens': 42, 'prompt_tokens': 100, 'cached_tokens': 5,
                 'reasoning_tokens': None, 'cache_control': {'type': 'ephemeral'},
                 'token_usage': {'completion_tokens': 42}, 'tokens': ['SYNTHETIC-public-token'],
                 'model_usage': {'completion_tokens': 42}, 'max_tokens': 123}
        counts = Counter()
        self.assertEqual(exporter.sanitize_json(value, counts), value)
        self.assertEqual(sum(counts.values()), 0)
        exporter.scan_residual(exporter.encode(value), Path('SYNTHETIC.json'))

    def test_secret_prefixes_are_not_placeholders(self):
        values = ('$syntheticsecretvalue', '{synthetic-review-secret-12345}',
                  'os.synthetic-review-secret-12345', 'self.synthetic-review-secret-12345',
                  'kwargs.synthetic-review-secret-12345', 'config.synthetic-review-secret-12345',
                  'environ.synthetic-review-secret-12345', '<synthetic-review-secret-12345>',
                  '[REDACTED:synthetic-review-secret-12345]', '${SYNTHETIC_API_KEY}SYNTHETIC-secret',
                  'self.config.import_passwordSYNTHETIC-secret')
        for value in values:
            with self.subTest(kind=value.split('.')[0][:8]):
                raw = exporter.encode({'api_key': value})
                out, _ = exporter.transform(raw, Path('SYNTHETIC.json'), 'solver_evidence')
                self.assertEqual(json.loads(out)['api_key'], exporter.MARKER)
                for quote in ('"', "'"):
                    text = 'api_key = ' + quote + value + quote
                    clean, _ = exporter.transform(text.encode(), Path('SYNTHETIC.txt'), 'legacy_source')
                    self.assertNotIn(value.encode(), clean)
                text = 'export SYNTHETIC_API_KEY=' + value
                clean, _ = exporter.transform(text.encode(), Path('SYNTHETIC.sh'), 'legacy_source')
                self.assertNotIn(value.encode(), clean)

    def test_complete_known_placeholders_are_preserved(self):
        for value in ('${SYNTHETIC_API_KEY}', '[REDACTED:EXPORT]', '[REDACTED]', '***',
                      '<SYNTHETIC_FROM_ENV>', "os.environ.get('SYNTHETIC_API_KEY')",
                      'os.getenv("SYNTHETIC_API_KEY")', "os.environ['SYNTHETIC_API_KEY']"):
            with self.subTest(kind=value[:8]):
                raw = exporter.encode({'api_key': value})
                self.assertEqual(exporter.transform(raw, Path('SYNTHETIC.json'), 'solver_evidence'), (raw, {}))

    def test_known_nonliteral_source_reference_preserves_python_syntax(self):
        raw = b'client = SYNTHETIC_CLIENT(\n    password=self.config.import_password,\n)\n'
        out, counts = exporter.transform(raw, Path('SYNTHETIC.py'), 'mini_source')
        self.assertEqual(out, raw)
        self.assertEqual(counts, {})
        ast.parse(out)

    def test_residual_check_does_not_trust_a_noop_redactor(self):
        cases = ((exporter.encode({'credentials': {'token': 'synthetic-review-secret-12345'}}), '.json'),
                 (b'{"api_key": "$syntheticsecretvalue"}\n', '.jsonl'),
                 (b'api_key = "os.synthetic-review-secret-12345"', '.txt'),
                 (b'export SYNTHETIC_API_KEY=$syntheticsecretvalue', '.sh'))
        with patch.object(exporter, 'sanitize_json', side_effect=lambda value, counts: value), \
                patch.object(exporter, 'text_scrub', side_effect=lambda text, counts: text):
            for raw, suffix in cases:
                with self.subTest(suffix=suffix), self.assertRaisesRegex(exporter.ExportError, 'unsafe residual'):
                    exporter.transform(raw, Path('SYNTHETIC' + suffix), 'solver_evidence')

    def test_portable_verify_independently_rejects_hash_valid_unsafe_content(self):
        with tempfile.TemporaryDirectory(prefix='.test-hardening-', dir=REPO) as temporary:
            root = Path(temporary)
            artifact = root / 'evidence/SYNTHETIC.json'
            artifact.parent.mkdir()
            raw = exporter.encode({'credentials': {'token': 'synthetic-review-secret-12345'}})
            artifact.write_bytes(raw)
            provenance = root / 'provenance'
            provenance.mkdir()
            manifest = exporter.encode({'files': [{'destination': 'evidence/SYNTHETIC.json',
                'export_bytes': len(raw), 'export_sha256': exporter.sha(raw)}],
                'summary': {'export_files': 1}})
            (provenance / 'export-manifest.json').write_bytes(manifest)
            (provenance / 'export-manifest.sha256').write_text(exporter.sha(manifest) + '\n')
            with patch.object(exporter, 'sanitize_json', side_effect=lambda value, counts: value), \
                    patch.object(exporter, 'text_scrub', side_effect=lambda text, counts: text), \
                    patch.object(exporter, 'discover', side_effect=AssertionError('must not read sources')), \
                    patch.object(exporter, 'git_head', side_effect=AssertionError('must not invoke git')):
                with self.assertRaisesRegex(exporter.ExportError, 'unsafe residual'):
                    exporter.verify(root)
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(exporter.main(['--source-base', str(root / 'SYNTHETIC-unavailable'),
                                                   '--destination', str(root), '--verify']), 2)


class IdentityHardeningTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='.test-identity-', dir=REPO)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.base = self.root / 'benchmark/experiments/baseline'
        self.mini = self.root / 'mini'
        self.identity = {}
        content = b'# SYNTHETIC source, never executed\n'
        for group, names in exporter.REQUIRED_IDENTITY_FILES.items():
            if group == 'baseline':
                names = names | exporter.REQUIRED_REPAIR_FILES
            source = self.base if group == 'baseline' else self.mini / 'src/minisweagent'
            self.identity[group] = {name: exporter.sha(content) for name in names}
            for name in names:
                self.write(source / name, content)
        for run in exporter.RUNS + exporter.GRADERS:
            (self.base / 'runs' / run).mkdir(parents=True, exist_ok=True)
        self.review = self.base / 'runs' / exporter.REVIEWS[0] / 'manifest.json'
        self.latest = self.base / 'runs' / exporter.REPAIRS[-1] / 'manifest.json'
        self.write(self.base / 'cohort.json', exporter.encode({'shards': {}}))
        self.save_identities()

    def write(self, path, raw):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)

    def save_identities(self):
        self.write(self.review, exporter.encode({'source_identity': self.identity}))
        self.write(self.latest, exporter.encode({'source_identity': self.identity,
                                               'producer_identity': self.identity}))

    def test_complete_required_manifests_and_bindings_succeed(self):
        *_, identities = exporter.discover(self.base, self.mini)
        self.assertTrue(identities)
        self.assertTrue(all(row['matches_pinned'] for row in identities))
        self.assertEqual({row['manifest'] for row in identities},
                         {str(self.review.relative_to(self.base)), str(self.latest.relative_to(self.base))})

    def test_missing_required_manifest_fails_even_with_other_identity_records(self):
        for path in (self.review, self.latest):
            with self.subTest(manifest=path.parent.name):
                self.save_identities()
                path.unlink()
                with self.assertRaisesRegex(exporter.ExportError, 'required identity manifest missing'):
                    exporter.discover(self.base, self.mini)

    def test_empty_missing_partial_or_invalid_groups_fail_closed(self):
        for path in (self.review, self.latest):
            keys = ('source_identity', 'producer_identity') if path == self.latest else ('source_identity',)
            for key in keys:
                for mutation in ('missing', 'empty', 'no-mini', 'partial-baseline', 'partial-mini', 'bad-hash'):
                    with self.subTest(manifest=path.parent.name, key=key, mutation=mutation):
                        self.save_identities()
                        manifest = json.loads(path.read_bytes())
                        if mutation == 'missing':
                            del manifest[key]
                        elif mutation == 'empty':
                            manifest[key] = {}
                        elif mutation == 'no-mini':
                            del manifest[key]['mini']
                        elif mutation.startswith('partial-'):
                            group = mutation.split('-')[1]
                            del manifest[key][group][sorted(manifest[key][group])[0]]
                        else:
                            manifest[key]['baseline']['baseline.py'] = 'SYNTHETIC-invalid-hash'
                        self.write(path, exporter.encode(manifest))
                        with self.assertRaises(exporter.ExportError):
                            exporter.discover(self.base, self.mini)

    def test_each_expected_source_file_is_required_not_just_nonempty_groups(self):
        for group, names in exporter.REQUIRED_IDENTITY_FILES.items():
            for name in names:
                with self.subTest(group=group, name=name):
                    manifest = {'source_identity': json.loads(json.dumps(self.identity))}
                    del manifest['source_identity'][group][name]
                    with self.assertRaises(exporter.ExportError):
                        exporter.validate_required_identity(manifest, ('source_identity',))
        for name in exporter.REQUIRED_REPAIR_FILES:
            with self.subTest(repair_file=name):
                manifest = {'source_identity': json.loads(json.dumps(self.identity)),
                            'producer_identity': self.identity}
                del manifest['source_identity']['baseline'][name]
                with self.assertRaises(exporter.ExportError):
                    exporter.validate_required_identity(manifest, ('source_identity', 'producer_identity'))

    def test_every_binding_must_match_not_only_latest_or_last_reference(self):
        for path in (self.review, self.latest):
            for key in (('source_identity', 'producer_identity') if path == self.latest else ('source_identity',)):
                with self.subTest(manifest=path.parent.name, key=key):
                    self.save_identities()
                    manifest = json.loads(path.read_bytes())
                    manifest[key]['baseline']['baseline.py'] = '0' * 64
                    self.write(path, exporter.encode(manifest))
                    with self.assertRaisesRegex(exporter.ExportError, 'refusing substituted source'):
                        exporter.discover(self.base, self.mini)


if __name__ == '__main__':
    unittest.main()
