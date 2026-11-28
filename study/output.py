"""Deterministic JSON/CSV/SVG publication and offline reproducibility checking."""
import csv
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

from .analysis import VIEWS, build_analysis
from .accounting import EvidenceError
from .plots import render_svg

ARTIFACTS = ('accounting.json', 'per_task.csv', 'policies.csv',
             'recorded.svg', 'normalized100.svg', 'hypothetical_cache.svg')


def json_default(value):
    if isinstance(value, Decimal):
        # Recorded price floats contain sub-picodollar binary artifacts. Keep
        # twelve decimal places in published JSON (CSV money uses eight), not
        # misleading values such as 1.2897986399999999.
        return float(value.quantize(Decimal('0.000000000001')))
    raise TypeError(f'Not JSON serializable: {type(value).__name__}')


def csv_text(rows):
    if not rows:
        raise EvidenceError('Refusing to publish an empty result table')
    columns = list(rows[0])
    if any(set(row) != set(columns) for row in rows):
        raise EvidenceError('Result rows have inconsistent columns')
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=columns, lineterminator='\n')
    writer.writeheader()
    for row in rows:
        writer.writerow({k: ('' if v is None else str(v).lower() if isinstance(v, bool)
                             else format(v, '.8f') if isinstance(v, Decimal) and k.endswith('_usd')
                             else v) for k, v in row.items()})
    return stream.getvalue()


def render_results(evidence, grader=None, check_expected=True):
    """Return {filename: UTF-8 text}; no filesystem writes or external services."""
    accounting, tasks, policies = build_analysis(evidence, grader, check_expected)
    content = {'accounting.json': json.dumps(accounting, default=json_default, ensure_ascii=True,
                                            sort_keys=True, indent=2, allow_nan=False) + '\n',
               'per_task.csv': csv_text(tasks), 'policies.csv': csv_text(policies)}
    for view in VIEWS:
        svg = render_svg(view, policies)
        # Validate the generated XML before replacing any published artifacts.
        ET.fromstring(svg)
        content[view + '.svg'] = svg
    return content


def immutable_input_roots(evidence=None, grader=None):
    """Freeze physical input locations before rendering or publishing anything."""
    repo = Path(__file__).resolve().parents[1]
    bases = (repo / 'evidence', Path(evidence) if evidence is not None else repo / 'evidence')
    roots = {repo / 'provenance', repo / 'implementation'}
    for base in bases:
        roots.update((base, base / 'runs', base / 'grader', base / 'grader' / 'runs'))
        # Include both lexical and physical siblings when the input is a symlink.
        for parent in (base.parent, base.resolve().parent):
            roots.update((parent / 'provenance', parent / 'implementation'))
    if grader is not None:
        roots.update((Path(grader), Path(grader) / 'runs'))
    # A directory symlink inside an input tree is also an input location, even
    # when its physical target is outside that tree. Do not follow cycles.
    resolved = {root.resolve() for root in roots}
    pending = list(resolved)
    while pending:
        for directory, dirs, files in os.walk(pending.pop(), followlinks=False):
            for name in dirs + files:
                path = Path(directory) / name
                if path.is_symlink():
                    target = path.resolve()
                    target = target if target.is_dir() else target.parent
                    if target not in resolved:
                        resolved.add(target)
                        pending.append(target)
    return frozenset(resolved)


def validate_output(output, protected_roots=()):
    """Reject input-tree destinations using real paths, without creating files."""
    output = Path(output).resolve()
    roots = immutable_input_roots() | frozenset(Path(p).resolve() for p in protected_roots)
    for root in roots:
        if output.is_relative_to(root):
            raise EvidenceError(f'Analysis output overlaps protected input tree: {root}')
    return output


def publish_results(content, output, *, protected_roots=()):
    output = validate_output(output, protected_roots)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.analysis-', dir=output.parent) as directory:
        staging = Path(directory)
        for name in ARTIFACTS:
            (staging / name).write_text(content[name], encoding='utf-8', newline='')
        output.mkdir(parents=True, exist_ok=True)
        for name in ARTIFACTS:
            os.replace(staging / name, output / name)


def verify_results(content, output):
    output = Path(output)
    differences = []
    for name in ARTIFACTS:
        path = output / name
        if not path.is_file() or path.read_bytes() != content[name].encode('utf-8'):
            differences.append(name)
    if differences:
        raise EvidenceError('Missing/stale generated results: ' + ', '.join(differences))
