#!/usr/bin/env python3
"""Offline, stdlib-only curated export. Never imports or executes archived code.

Run with python3 -I -B. Export requires fresh owned trees; a completed export can
only be verified, never overwritten. Frozen source paths/hashes are not rebased.
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys

DEFAULT_SOURCE = Path('/Users/a0s1f2c/AIP/wibey_scratchpad/deepswe_inference_research_20261116/repos/deep-swe-benchmark/experiments/swebench_lite_baseline')
DEFAULT_DESTINATION = Path(__file__).resolve().parents[1]
REVIEWS = (
    'review-pilot-high-q30-fresh20261125-161509',
    'review-pilot-minimal-q30-fresh20261125-174138',
    'review-pilot-high-q30-history-20261125-190829',
)
REPAIRS = ('repair-fresh-20261125-215551', 'repair-fresh-20261125-225753')
RAW_RUNS = tuple(f'{x}-001' for x in 'abcde') + ('c-missing-001', 'd-missing-001')
FULL_RUNS = tuple(f'{x}-baseline-high-steps100-001' for x in 'abcde')
RUNS = RAW_RUNS + REVIEWS + REPAIRS + FULL_RUNS + ('export-baseline-high-steps100-001',)
GRADERS = ('eval-001', 'repair-evaluation-20261125-215551', 'grade-baseline-high-20261126-214154')
BENCHMARK_PIN = '4ab5e10abf057d79add14f525be2057d55dca03b'
MINI_PIN = '04d809ceab9df28f9adaed044884180159172930'
MARKER = '[REDACTED:EXPORT]'
ALLOWED_SUFFIXES = {'.json', '.jsonl', '.log', '.yaml', '.yml', '.py', '.patch', '.diff', '.txt', '.sha256', '.csv', '.sh', '.toml', '.md', '.typed', '.tcss'}
SENSITIVE_KEY = re.compile(r'^(?:api[_-]?key|(?:\w+[_-])?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token)|authorization|proxy_authorization|password|passwd|client[_-]?secret|private[_-]?key|secret[_-]?key|credential|credentials|token|cookie|set-cookie)$', re.I)
GOLD_KEYS = {'test_patch', 'gold_patch', 'reference_patch', 'solution_patch', 'gold', 'gold_solution', 'input_test_data', 'test_body', 'test_bodies'}
PRIVATE_BLOCK = re.compile(r'-----BEGIN (?:[A-Z0-9 ]*PRIVATE KEY|OPENSSH PRIVATE KEY)-----.*?-----END (?:[A-Z0-9 ]*PRIVATE KEY|OPENSSH PRIVATE KEY)-----', re.S)
LITERAL_KEYS = re.compile(r'\b(?:sk-(?:proj-|ant-)?[A-Za-z0-9_-]{16,}|AIza[A-Za-z0-9_-]{30,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[A-Z0-9]{16})\b')
BEARER = re.compile(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}')
ASSIGNMENT = re.compile(r'''(?ix)(["']?(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth[_-]?token|authorization|password|passwd|client[_-]?secret|private[_-]?key|secret[_-]?key)["']?\s*[:=]\s*)(["'])([^\r\n]*?)(\2)''')
UNQUOTED = re.compile(r'(?im)^(\s*(?:export\s+)?(?:[A-Z0-9]+_)*(?:API_KEY|ACCESS_TOKEN|AUTH_TOKEN|PASSWORD|CLIENT_SECRET)\s*[=:]\s*)([^\s\r\n#\'\"]+)\s*$')
# Only complete, recognizable placeholders/references, never arbitrary prefixes.
SAFE_PLACEHOLDER = re.compile(r'''(?x)
    \[REDACTED(?::EXPORT)?\] | \*{3,} |
    <(?:SYNTHETIC_FROM_ENV|REDACTED|API_KEY|YOUR_API_KEY)> |
    \$\{[A-Z_][A-Z0-9_]*\} |
    (?:os\.environ\.get|os\.getenv|environ\.get)\(['"][A-Z_][A-Z0-9_]*['"]\) |
    (?:os\.)?environ\[['"][A-Z_][A-Z0-9_]*['"]\] |
    self\.config\.import_password,?
''')
REQUIRED_IDENTITY_FILES = {
    'baseline': frozenset(('baseline.py', 'baseline_budget.py', 'free_tier_model.py', 'quota.py',
        'research/cache_model.py', 'research/common.py', 'research/history.py',
        'research/metrics.py', 'research/mini_agent.py', 'research/pilot.py',
        'research/pilot_investigation.py', 'research/pilot_policy.py', 'research/pilot_review.py',
        'research/pilot_runtime.py', 'research/review_compare.py', 'research/review_context.py',
        'research/seeds.py', 'research/study.py')),
    'mini': frozenset('''
        __init__.py __main__.py agents/__init__.py agents/default.py agents/interactive.py
        agents/utils/__init__.py agents/utils/prompt_user.py config/__init__.py
        config/benchmarks/__init__.py environments/__init__.py environments/docker.py
        environments/extra/__init__.py environments/extra/bubblewrap.py environments/extra/contree.py
        environments/extra/swerex_docker.py environments/extra/swerex_modal.py environments/local.py
        environments/singularity.py exceptions.py models/__init__.py models/extra/__init__.py
        models/extra/roulette.py models/litellm_model.py models/litellm_response_model.py
        models/litellm_textbased_model.py models/openrouter_model.py models/openrouter_response_model.py
        models/openrouter_textbased_model.py models/portkey_model.py models/portkey_response_model.py
        models/requesty_model.py models/test_models.py models/utils/__init__.py models/utils/actions_text.py
        models/utils/actions_toolcall.py models/utils/actions_toolcall_response.py
        models/utils/anthropic_utils.py models/utils/cache_control.py models/utils/content_string.py
        models/utils/openai_multimodal.py models/utils/retry.py run/__init__.py run/benchmarks/__init__.py
        run/benchmarks/programbench.py run/benchmarks/swebench.py run/benchmarks/swebench_single.py
        run/benchmarks/utils/__init__.py run/benchmarks/utils/batch_progress.py run/benchmarks/utils/common.py
        run/extra/__init__.py run/hello_world.py run/mini.py run/utilities/__init__.py run/utilities/config.py
        run/utilities/inspector.py run/utilities/mini_extra.py utils/__init__.py utils/log.py utils/serialize.py
    '''.split()),
}
REQUIRED_REPAIR_FILES = frozenset('''
    evaluate.py research/conditional_repair.py research/contracts.py research/controller.py
    research/evidence.py research/native_adapter.py research/repair.py research/repair_archive.py
    research/repair_grading.py research/repair_native.py research/repair_sandbox.py
'''.split())


class ExportError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ExportError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + '\n').encode()


def relative(value):
    p = PurePosixPath(value)
    require(not p.is_absolute() and '..' not in p.parts and bool(p.parts), 'unsafe relative path')
    return p


def regular_read(path):
    # O_NOFOLLOW guards the leaf; every ancestor is separately checked below.
    for parent in (path, *path.parents):
        require(not parent.is_symlink(), 'symlink refused: ' + str(path))
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
    with os.fdopen(fd, 'rb') as stream:
        require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), 'nonregular input refused')
        return stream.read()


def credential_name(path):
    n = path.name.lower()
    return (n == '.env' or n.startswith('.env.') or n in {'id_rsa', 'id_ed25519', 'credentials', 'credentials.json', 'secrets.json', 'token.json', 'tokens.json'}
            or path.suffix.lower() in {'.pem', '.key', '.p12', '.pfx', '.keystore'}
            or bool(re.search(r'(?:quota.*ledger|ledger.*quota)', n)))


def denied(path):
    parts = [x.lower() for x in path.parts]
    if any(x in {'.git', '.venv', 'venv', '__pycache__', '.runtime', '.cache', 'node_modules'} for x in parts):
        return 'workspace/runtime/cache excluded'
    if credential_name(path):
        return 'credential filename or actual quota ledger; contents not read'
    if any('reasoning' in x or 'diagnostic' in x or 'gateway' in x or 'nano' in x for x in parts):
        # Selected failure-diagnostics.json is evidence, not an unrelated diagnostic campaign.
        if path.name != 'failure-diagnostics.json':
            return 'unselected reasoning/diagnostic/gateway/Nano source'
    return None


def text_scrub(text, counts):
    for pattern, label in ((PRIVATE_BLOCK, 'private_key_block'), (LITERAL_KEYS, 'literal_credential'), (BEARER, 'bearer_credential')):
        text, n = pattern.subn(MARKER, text)
        counts[label] += n

    def assignment(match):
        value = match.group(3)
        if not value or SAFE_PLACEHOLDER.fullmatch(value):
            return match.group(0)
        counts['sensitive_literal_assignment'] += 1
        return match.group(1) + match.group(2) + MARKER + match.group(4)

    text = ASSIGNMENT.sub(assignment, text)

    def unquoted(match):
        if SAFE_PLACEHOLDER.fullmatch(match.group(2)):
            return match.group(0)
        counts['sensitive_unquoted_assignment'] += 1
        return match.group(1) + MARKER

    return UNQUOTED.sub(unquoted, text)


def sanitize_json(value, counts):
    if isinstance(value, dict):
        # Dataset-shaped records never retain gold patches, even under generic patch keys.
        dataset_row = 'instance_id' in value and ('problem_statement' in value or 'base_commit' in value)
        out = {}
        for key, child in value.items():
            low = key.lower()
            if low in GOLD_KEYS or (dataset_row and low in {'patch', 'tests', 'test', 'fail_to_pass', 'pass_to_pass'}):
                if child not in (None, '', [], {}, MARKER):
                    counts['gold_or_test_body_field'] += 1
                out[key] = MARKER if child not in (None, '', [], {}) else child
            elif SENSITIVE_KEY.fullmatch(key) and not (isinstance(child, str) and SAFE_PLACEHOLDER.fullmatch(child)):
                counts['sensitive_json_value'] += 1
                out[key] = MARKER
            else:
                out[key] = sanitize_json(child, counts)
        return out
    if isinstance(value, list):
        return [sanitize_json(x, counts) for x in value]
    if isinstance(value, str):
        return text_scrub(value, counts)
    return value


def scan_residual(raw, path):
    """Validate output independently of the mutating redaction functions."""
    def scan_text(text):
        require(not any(pattern.search(text) for pattern in (PRIVATE_BLOCK, LITERAL_KEYS, BEARER)),
                'unsafe residual content: ' + str(path))
        for match in ASSIGNMENT.finditer(text):
            require(not match.group(3) or SAFE_PLACEHOLDER.fullmatch(match.group(3)),
                    'unsafe residual content: ' + str(path))
        for match in UNQUOTED.finditer(text):
            require(SAFE_PLACEHOLDER.fullmatch(match.group(2)),
                    'unsafe residual content: ' + str(path))

    def scan_json(value):
        if isinstance(value, dict):
            dataset_row = 'instance_id' in value and ('problem_statement' in value or 'base_commit' in value)
            for key, child in value.items():
                if SENSITIVE_KEY.fullmatch(key):
                    require(isinstance(child, str) and SAFE_PLACEHOLDER.fullmatch(child),
                            'unsafe residual content: ' + str(path))
                if key.lower() in GOLD_KEYS or (dataset_row and key.lower() in {'patch', 'tests', 'test', 'fail_to_pass', 'pass_to_pass'}):
                    require(child in (None, '', [], {}, MARKER), 'unsafe residual hidden body: ' + str(path))
                scan_json(child)
        elif isinstance(value, list):
            for child in value:
                scan_json(child)
        elif isinstance(value, str):
            scan_text(value)

    text = raw.decode('utf-8')
    require('\x00' not in text, 'binary NUL refused: ' + str(path))
    if path.suffix == '.json':
        scan_json(json.loads(text))
    elif path.suffix == '.jsonl':
        for line in text.splitlines():
            if line.strip():
                scan_json(json.loads(line))
    else:
        scan_text(text)


def transform(raw, path, role):
    counts = Counter()
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        raise ExportError('unknown binary refused: ' + str(path)) from None
    require('\x00' not in text, 'binary NUL refused: ' + str(path))
    # Grader full logs contain generated test-patch diffs. Keep only timestamped
    # operational messages; discard every diff/body continuation and patch line.
    if role == 'grader' and path.suffix == '.log':
        kept = []
        for line in text.splitlines(keepends=True):
            if (re.match(r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d[,\.]\d+ - ', line)
                    and not re.search(r'(?i)(patch|diff|test.code|test.body|gold|reference|\\n|```)', line)):
                kept.append(line)
            else:
                counts['grader_log_body_line_omitted'] += 1
        text = '# Export derivative: timestamped status messages only; all patch/test-body continuation lines omitted.\n' + ''.join(kept)
    if path.suffix == '.json':
        try:
            value = json.loads(text)
        except (ValueError, RecursionError):
            raise ExportError('invalid JSON refused: ' + str(path)) from None
        cleaned = sanitize_json(value, counts)
        if sum(counts.values()):
            text = encode(cleaned).decode()
    elif path.suffix == '.jsonl':
        lines = []
        for line in text.splitlines():
            if not line.strip():
                lines.append(line)
                continue
            try:
                cleaned = sanitize_json(json.loads(line), counts)
            except (ValueError, RecursionError):
                raise ExportError('invalid JSONL refused: ' + str(path)) from None
            lines.append(json.dumps(cleaned, ensure_ascii=False))
        if sum(counts.values()):
            text = '\n'.join(lines) + '\n'
    else:
        text = text_scrub(text, counts)
    # Revalidate without reusing the redactor as its own oracle.
    scan_residual(text.encode('utf-8'), path)
    return text.encode('utf-8'), dict(sorted((k, v) for k, v in counts.items() if v))


def git_head(root):
    result = subprocess.run(['git', '-C', str(root), 'rev-parse', 'HEAD'], capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def validate_required_identity(manifest, keys):
    for key in keys:
        identity = manifest.get(key)
        require(isinstance(identity, dict), 'required manifest source identity missing')
        for group, required_files in REQUIRED_IDENTITY_FILES.items():
            if key == 'source_identity' and 'producer_identity' in keys and group == 'baseline':
                required_files = required_files | REQUIRED_REPAIR_FILES
            bindings = identity.get(group)
            require(isinstance(bindings, dict) and required_files <= bindings.keys(),
                    'required manifest source identity group/files missing: ' + group)
            for name, pinned in bindings.items():
                relative(name)
                require(isinstance(pinned, str) and re.fullmatch('[0-9a-f]{64}', pinned),
                        'invalid required source identity hash')


def discover(base, mini):
    candidates = []
    exclusions = []
    inventories = []
    missing = []

    def excluded(path, origin, reason):
        exclusions.append({'origin_relative_path': origin, 'reason': reason, 'bytes': path.lstat().st_size if path.exists() or path.is_symlink() else None})

    def add(path, origin, destination, role):
        why = denied(Path(origin))
        if path.is_symlink():
            why = 'symlink; target not followed'
        if why:
            excluded(path, origin, why)
            return
        if not path.exists():
            missing.append({'origin_relative_path': origin, 'reason': 'source file missing; not treated as zero bytes/usage'})
            return
        require(path.is_file(), 'nonregular candidate refused: ' + origin)
        require(path.suffix.lower() in ALLOWED_SUFFIXES or path.name in {'LICENSE', 'NOTICE', 'COPYING'}, 'unknown file type refused: ' + origin)
        candidates.append((path, origin, destination, role))

    def tree(root):
        # No symlink traversal, including directory symlinks.
        for directory, dirs, files in os.walk(root, followlinks=False):
            dirs.sort()
            files.sort()
            for name in list(dirs):
                p = Path(directory) / name
                if p.is_symlink():
                    yield p
                    dirs.remove(name)
            for name in files:
                yield Path(directory) / name

    for run in RUNS + GRADERS:
        root = base / 'runs' / run
        require(root.is_dir() and not root.is_symlink(), 'required selected run missing or symlink: ' + run)
        files = list(tree(root))
        inventories.append({'run': run, 'files': len(files), 'bytes': sum(p.lstat().st_size for p in files), 'role': 'grader' if run in GRADERS else 'solver_evidence'})
        for path in files:
            rel = path.relative_to(root)
            origin = str(path.relative_to(base))
            role = 'grader' if run in GRADERS else 'solver_evidence'
            destination = str(Path('evidence/grader' if run in GRADERS else 'evidence/runs') / run / rel)
            if path.name in {'dataset.jsonl', 'test.jsonl', 'test_output.txt', 'eval.sh', 'Dockerfile', 'test.patch', 'test_patch.diff', 'gold.patch', 'reference.patch'} or 'prepared' in rel.parts:
                excluded(path, origin, 'dataset/gold/input-test-data/generated-test-body excluded; grader outcomes retained separately')
            elif any(x.lower() in {'build', 'builds', 'docker', 'images', 'build_context'} for x in rel.parts) or path.name.startswith('build_image'):
                excluded(path, origin, 'Docker build context/full build log excluded')
            else:
                add(path, origin, destination, role)

    # Extract exact pinned filenames from every selected manifest and source audit.
    identities = []
    refs = {'baseline': {}, 'mini': {}}
    identity_files = []
    required_manifests = {
        'runs/' + REVIEWS[0] + '/manifest.json': ('source_identity',),
        'runs/' + REPAIRS[-1] + '/manifest.json': ('source_identity', 'producer_identity'),
    }
    for name, keys in required_manifests.items():
        path = base / name
        require(path.is_file() and not path.is_symlink(), 'required identity manifest missing: ' + name)
        validate_required_identity(json.loads(regular_read(path)), keys)
    for run in REVIEWS + REPAIRS:
        root = base / 'runs' / run
        identity_files.extend(sorted(root.rglob('*manifest*.json')))
        identity_files.extend(sorted(root.rglob('source-audit.json')))

    def walk_identity(value, file, pointer=''):
        if isinstance(value, dict):
            for key, child in value.items():
                loc = pointer + '/' + key
                if key in {'source_identity', 'producer_identity'} and isinstance(child, dict):
                    for group in ('baseline', 'mini'):
                        if isinstance(child.get(group), dict):
                            for name, pinned in child[group].items():
                                if isinstance(pinned, str) and re.fullmatch('[0-9a-f]{64}', pinned):
                                    relative(name)
                                    refs[group][name] = pinned
                                    identities.append({'manifest': str(file.relative_to(base)), 'pointer': loc + '/' + group + '/' + name, 'source_group': group, 'source_file': name, 'pinned_sha256': pinned})
                walk_identity(child, file, loc)
        elif isinstance(value, list):
            for i, child in enumerate(value):
                walk_identity(child, file, pointer + '/' + str(i))

    for path in sorted(set(identity_files)):
        walk_identity(json.loads(regular_read(path)), path)
    require(refs['baseline'] and refs['mini'], 'frozen source identity extraction failed')
    core = set(refs['baseline']) | {'baseline.py', 'evaluate.py', 'free_tier_model.py', 'quota.py', 'profile.json', 'cohort.json', 'research/__init__.py', 'research/phase0.py', 'research/run.py'}
    # Only existing relevant protocol tests; recursively close their sibling imports.
    tests = {'test_baseline.py', 'test_evaluate.py', 'test_adapter.py', 'research/pilot_tests.py', 'research/pilot_investigation_tests.py', 'research/_review_test_support.py', 'research/test_review_compare.py', 'research/test_review_context.py', 'research/test_conditional_repair.py'}
    tests.update(str(p.relative_to(base)) for pattern in ('test_pilot_*.py', 'test_repair_*.py') for p in (base / 'research').glob(pattern))
    core.update(name for name in tests if (base / name).is_file())
    pending = list(core)
    while pending:
        name = pending.pop()
        path = base / name
        if path.suffix != '.py' or not path.is_file() or denied(Path(name)):
            continue
        syntax = ast.parse(regular_read(path).decode('utf-8'), filename=name)
        dependencies = set()
        for node in ast.walk(syntax):
            if isinstance(node, ast.ImportFrom) and node.level:
                if node.module:
                    dependencies.add(str(Path(name).parent / (node.module.replace('.', '/') + '.py')))
                else:
                    dependencies.update(str(Path(name).parent / (x.name + '.py')) for x in node.names)
            elif isinstance(node, ast.Import):
                dependencies.update(x.name.replace('.', '/') + '.py' for x in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                dependencies.add(node.module.replace('.', '/') + '.py')
        for dep in sorted(dependencies):
            if dep not in core and (base / dep).is_file() and not denied(Path(dep)):
                core.add(dep)
                pending.append(dep)
    for name in sorted(core):
        add(base / name, name, 'implementation/legacy/' + name, 'legacy_source' if name.endswith('.py') else 'public_config')
    complete = base / '.runtime/config/complete.yaml'
    # Explicit single public config exception; never traverse .runtime or copy ledgers.
    if complete.is_file() and not complete.is_symlink():
        candidates.append((complete, '.runtime/config/complete.yaml', 'implementation/legacy/.runtime/config/complete.yaml', 'public_config'))
    else:
        missing.append({'origin_relative_path': '.runtime/config/complete.yaml', 'reason': 'complete config unavailable; baseline configure can generate it using pinned Mini'})
    for path in tree(mini / 'src/minisweagent'):
        rel = path.relative_to(mini)
        if '__pycache__' in rel.parts:
            excluded(path, 'mini-swe-agent/' + str(rel), 'generated Python bytecode; not source')
        else:
            add(path, 'mini-swe-agent/' + str(rel), 'implementation/mini-swe-agent/' + str(rel), 'mini_source')
    for name in ('LICENSE.md', 'pyproject.toml', 'README.md'):
        add(mini / name, 'mini-swe-agent/' + name, 'implementation/mini-swe-agent/' + name, 'upstream_license' if 'LICENSE' in name else 'upstream_packaging')
    benchmark = base.parents[1]
    licenses = [p for p in benchmark.iterdir() if p.is_file() and any(t in p.name.lower() for t in ('license', 'copying', 'notice'))]
    for path in licenses:
        add(path, 'benchmark/' + path.name, 'implementation/benchmark/' + path.name, 'upstream_license')
    if not licenses:
        missing.append({'origin_relative_path': 'benchmark/{LICENSE,COPYING,NOTICE}', 'reason': 'no root benchmark license present in source; none invented'})
    # Record genuinely missing historical trajectories using original run plans.
    for run in RAW_RUNS + FULL_RUNS:
        plan_path = base / 'runs' / run / 'run-plan.json'
        if plan_path.is_file():
            plan = json.loads(regular_read(plan_path))
        else:
            plan = {}
            missing.append({'origin_relative_path': str(plan_path.relative_to(base)), 'reason': 'original run plan unavailable; cohort shard defines expected trajectories'})
        expected = plan.get('instance_ids', plan.get('instances', []))
        if not isinstance(expected, list):
            expected = []
        if not expected:
            shard = run[0]
            expected = json.loads(regular_read(base / 'cohort.json'))['shards'].get(shard, [])
            if '-missing-' in run:
                expected = expected[1:]
        for iid in expected:
            if isinstance(iid, dict):
                iid = iid.get('instance_id')
            if not isinstance(iid, str):
                continue
            path = base / 'runs' / run / iid / (iid + '.traj.json')
            if not path.exists():
                missing.append({'origin_relative_path': str(path.relative_to(base)), 'reason': 'expected historical trajectory absent; failed/missing is not zero usage'})
    identity_report = []
    for row in identities:
        root = base if row['source_group'] == 'baseline' else mini / 'src/minisweagent'
        path = root / row['source_file']
        actual = sha(regular_read(path)) if path.is_file() else None
        row = dict(row, available_source_sha256=actual, matches_pinned=actual == row['pinned_sha256'])
        identity_report.append(row)
    # Required manifests/groups/files were checked above; do not accept all([]).
    for manifest in required_manifests:
        require(any(row['manifest'] == manifest for row in identity_report),
                'required source identity bindings missing')
    require(identity_report and all(row['matches_pinned'] for row in identity_report),
            'pinned protocol source unavailable; refusing substituted source')
    return candidates, exclusions, inventories, missing, identity_report


def verify(destination):
    root = destination
    manifest_path = root / 'provenance/export-manifest.json'
    manifest_raw = regular_read(manifest_path)
    expected = regular_read(root / 'provenance/export-manifest.sha256').decode().split()[0]
    require(sha(manifest_raw) == expected, 'export manifest checksum mismatch')
    manifest = json.loads(manifest_raw)
    paths = set()
    redactions = Counter()
    for row in manifest['files']:
        rel = str(relative(row['destination']))
        require(rel not in paths, 'duplicate manifest destination')
        require(rel.startswith(('evidence/', 'implementation/', 'provenance/')), 'unexpected ownership in manifest')
        paths.add(rel)
        path = root / rel
        data = regular_read(path)
        require(len(data) == row['export_bytes'] and sha(data) == row['export_sha256'], 'portable hash/size mismatch: ' + rel)
        scan_residual(data, path)
        if rel.startswith('evidence/runs/'):
            require(path.name not in {'dataset.jsonl', 'test.jsonl', 'test_output.txt', 'eval.sh'}, 'grader/input test data in solver evidence')
        redactions.update(row.get('redactions', {}))
    paths.update({'provenance/export-manifest.json', 'provenance/export-manifest.sha256'})
    actual = set()
    for owned in ('evidence', 'implementation', 'provenance'):
        for directory, dirs, files in os.walk(root / owned, followlinks=False):
            for name in dirs + files:
                p = Path(directory) / name
                require(not p.is_symlink(), 'symlink in export: ' + str(p))
            for name in files:
                actual.add(str((Path(directory) / name).relative_to(root)))
    # A separately authored reproduction guide may coexist with the export.
    # It is neither overwritten nor claimed as hash-verified evidence. Every
    # other unexpected file, especially within evidence or vendored code, fails.
    documentation = actual - paths
    require(documentation <= {'implementation/REPRODUCE.md'}, 'untracked files in exporter-owned trees')
    require(not (paths - actual), 'missing files in exporter-owned trees')
    require(manifest['summary']['export_files'] == len(manifest['files']), 'manifest summary count mismatch')
    total = sum((root / p).stat().st_size for p in paths)
    return {'verified': True, 'claim': 'portable exported hashes and credential scan only; not frozen-bundle execution or source revalidation', 'files': len(paths), 'bytes': total, 'redactions': dict(sorted(redactions.items())), 'separate_unverified_documentation': sorted(documentation)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-base', type=Path, default=DEFAULT_SOURCE)
    parser.add_argument('--mini-source', type=Path, help='upstream Mini checkout, never site-packages')
    parser.add_argument('--destination', type=Path, default=DEFAULT_DESTINATION)
    parser.add_argument('--verify', action='store_true', help='offline verification, no source checkout required')
    parser.add_argument('--inventory-only', action='store_true', help='inventory and resolve closure; write nothing')
    parser.add_argument('--max-total-bytes', type=int, default=256 * 1024 * 1024)
    args = parser.parse_args(argv)
    destination = args.destination.absolute()
    try:
        if args.verify or (destination / 'provenance/export-manifest.json').exists():
            print(json.dumps(verify(destination), sort_keys=True))
            return 0
        base = args.source_base.absolute()
        mini = args.mini_source.absolute() if args.mini_source else base.parents[2] / 'mini-swe-agent'
        require(base.is_dir() and mini.is_dir(), 'source directories missing')
        require(base != destination and base not in destination.parents and destination not in base.parents, 'source/destination overlap')
        require(mini != destination and mini not in destination.parents and destination not in mini.parents, 'Mini/destination overlap')
        for owned in ('evidence', 'implementation', 'provenance'):
            p = destination / owned
            require(not p.is_symlink(), 'symlink owned tree refused')
            require(not p.exists() or (p.is_dir() and not any(p.iterdir())), 'fresh exporter-owned directories required; unknown files are never overwritten: ' + str(p))
        candidates, exclusions, inventory, missing, identities = discover(base, mini)
        destinations = [x[2] for x in candidates]
        require(len(set(destinations)) == len(destinations), 'duplicate planned export path')
        original_bytes = sum(x[0].stat().st_size for x in candidates)
        summary = {'selected_runs': len(RUNS), 'grader_runs': len(GRADERS), 'candidate_files': len(candidates), 'candidate_bytes': original_bytes, 'excluded_files': len(exclusions), 'excluded_bytes': sum(x['bytes'] or 0 for x in exclusions), 'max_total_bytes': args.max_total_bytes}
        print(json.dumps({'inventory_before_export': summary, 'runs': inventory}, sort_keys=True), flush=True)
        require(original_bytes <= args.max_total_bytes, 'inventory exceeds explicit size ceiling; no output written')
        if args.inventory_only:
            return 0
        # Scan every selected byte before creating any evidence. Never print values.
        pending = []
        rows = []
        totals = Counter()
        for path, origin, dest, role in candidates:
            raw = regular_read(path)
            out, redactions = transform(raw, path, 'grader' if role == 'grader' else role)
            totals.update(redactions)
            rows.append({'origin_relative_path': origin, 'destination': dest, 'role': role, 'original_sha256': sha(raw), 'export_sha256': sha(out), 'original_bytes': len(raw), 'export_bytes': len(out), 'redaction_count': sum(redactions.values()), 'redactions': redactions, 'policy': 'curated-offline-v1', 'byte_identical': out == raw})
            pending.append((dest, out))
        benchmark_head = git_head(base)
        mini_head = git_head(mini)
        require(benchmark_head == BENCHMARK_PIN and mini_head == MINI_PIN, 'checkout commit differs from requested provenance pin')
        metadata = {
            'schema': 1,
            'source_base': str(base),
            'origin_namespaces': {'unprefixed': 'relative to source_base', 'mini-swe-agent/': str(mini), 'benchmark/': str(base.parents[1])},
            'benchmark_commit': benchmark_head, 'mini_commit': mini_head, 'mini_version': '2.4.6',
            'selected_runs': list(RUNS), 'grader_runs': list(GRADERS),
            'frozen_bundle_portability': 'Frozen manifests/source-audits retain original absolute paths and original hashes. They are archival evidence and cannot be executed after relocation as-is. Redacted derivatives may not pass original artifact hashes. No frozen identity is rewritten. --verify checks only this export.',
            'fresh_reproduction': {
                'requirements': 'External dependencies, explicit dataset download consent, model credentials supplied at runtime, provider quota, and Docker are needed for NEW experiments; none run by this exporter. Install the vendored Mini 2.4.6 source and original dependency metadata. Historical SDK/LiteLLM versions are not fully pinned.',
                'legacy_root': 'implementation/legacy',
                'commands_from_repository_root': [
                    'python3 -I -B implementation/legacy/baseline.py configure --output .runtime/config/complete.yaml',
                    'python3 -I -B implementation/legacy/baseline.py prepare --download --prepared-dir .runtime/prepared',
                    'python3 -I -B implementation/legacy/baseline.py run --shard a --step-limit 100 --quota-scope PUBLIC_SCOPE --quota-window PUBLIC_RESET_WINDOW --output runs/new-baseline-a',
                    'python3 -I -B implementation/legacy/research/study.py pilot --prepare --bundle runs/new-review --review-context fresh --reasoning-effort high --max-output-tokens 30000',
                ],
                'notes': 'The baseline run command only plans unless --execute is explicitly added. Pilot fresh preparation needs NEW native seeds in the legacy runs layout; exported historical bundles are not runnable substitutes. Review --help for selected-mode policy values before running a new experiment. No actual credentials or quota ledger are exported.'
            },
            'cost_scope': 'Selected-bundle saved usage/accounting only. Excludes other workspace debugging, operational campaigns and other provider use. Not a $100 invoice reconciliation.',
            'license_status': 'Mini LICENSE.md and original attribution/AI footers preserved. Benchmark has no root license file in source; no license grant invented.',
            'redaction_policy': {
                'credential_patterns': 'Known API-key prefixes, bearer literals, private-key blocks; entire values of sensitive JSON keys (including containers and exact token, not token-usage/cache metrics); quoted/unquoted sensitive assignments. Only full-match known placeholders/configuration references are exempt. Independent residual validation scans every export.',
                'hidden_data': 'No dataset.jsonl, prepared/test.jsonl, generated eval.sh, test_output.txt, Docker build context or test-patch files. Explicit gold/reference/test-body JSON fields redacted in any retained record; solver-generated A.patch/submitted.patch/predictions preserved.',
                'grader_logs': 'Only timestamped status lines retained; patch-related lines and all continuation/body lines omitted. Separate grader tree is not a solver input.',
                'safety': 'No network, archive execution, imports of archived source, Docker, actual secret-file reads or quota-ledger reads. Unknown binary/type fails closed. Symlinks excluded without following. No source edits. Fresh owned trees only; deterministic rerun verifies without overwriting.'
            },
            'redactions': dict(sorted(totals.items())), 'unresolved_redaction_issues': [],
        }
        generated = {
            'provenance/source-provenance.json': metadata,
            'provenance/inventory.json': {'summary': summary, 'runs': inventory},
            'provenance/exclusions.json': {'files': sorted(exclusions, key=lambda x: x['origin_relative_path']), 'scope': 'Every omitted file encountered in selected trees is listed. All unselected run directories are outside this export; no workspace-wide scan.'},
            'provenance/missing-artifacts.json': {'missing': missing, 'policy': 'Absence is not zero usage, zero cost or an empty trajectory. No synthetic evidence files are created.'},
            'provenance/source-identities.json': {'bindings': identities, 'all_available_match_pinned': all(x['matches_pinned'] for x in identities)},
        }
        for dest, value in sorted(generated.items()):
            out = encode(value)
            pending.append((dest, out))
            rows.append({'origin_relative_path': None, 'destination': dest, 'role': 'generated_provenance', 'original_sha256': None, 'export_sha256': sha(out), 'original_bytes': None, 'export_bytes': len(out), 'redaction_count': 0, 'redactions': {}, 'policy': 'curated-offline-v1', 'byte_identical': False})
        manifest = {'schema': 1, 'policy': 'curated-offline-v1', 'summary': dict(summary, export_files=len(rows), export_bytes=sum(len(x[1]) for x in pending), redaction_count=sum(totals.values())), 'files': sorted(rows, key=lambda x: x['destination'])}
        manifest_raw = encode(manifest)
        pending.extend([('provenance/export-manifest.json', manifest_raw), ('provenance/export-manifest.sha256', (sha(manifest_raw) + '  export-manifest.json\n').encode())])
        require(sum(len(x[1]) for x in pending) <= args.max_total_bytes, 'final export exceeds size ceiling')
        # Validate every destination and ancestor before creating any file.
        for dest, _ in pending:
            path = destination / str(relative(dest))
            for parent in (path, *path.parents):
                require(not parent.is_symlink(), 'destination symlink refused')
            require(not path.exists(), 'refusing overwrite: ' + dest)
        for dest, out in pending:
            path = destination / dest
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('xb') as stream:
                stream.write(out)
        print(json.dumps(verify(destination), sort_keys=True))
        return 0
    except (ExportError, OSError, ValueError, KeyError, TypeError) as error:
        # Only controlled messages/exception types, never raw input values.
        message = str(error) if isinstance(error, ExportError) else type(error).__name__
        print(json.dumps({'error': message, 'export_complete': False}), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
