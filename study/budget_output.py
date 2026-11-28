"""Deterministic publication of budget-only JSON/CSV/SVG artifacts."""
from html import escape
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from .accounting import EvidenceError
from .budgets import BUDGETS, LABELS, POLICIES, VIEWS, build_budget_analysis
from .output import csv_text, immutable_input_roots, json_default, validate_output

ARTIFACTS = ('budget_accounting.json', 'budget_per_task.csv', 'budget_policies.csv',
             'budget_recorded.svg', 'budget_cache.svg', 'budget_success_by_queries.svg')
COLORS = {'baseline': '#2563a6', 'baseline_high': '#9b392b', 'high_fresh_repair': '#357c41'}


def render_svg(view, policies, *, by_queries=False):
    """Discrete cap samples only: never connect fixed-trace samples as predictions."""
    if view not in VIEWS:
        raise EvidenceError('Unknown budget plot view')
    rows = [p for p in policies if p['view'] == view]
    if not rows:
        raise EvidenceError('No budget points to plot')
    width, height = 1040, 660
    left, right, top, bottom = 88, 928, 130, 480
    max_x = max(float(p['budget'] if by_queries else p['plot_cost_usd']) for p in rows)
    max_x = max(1, max_x * 1.12)
    def x(value):
        return left + float(value) / max_x * (right - left)
    def y(value):
        return bottom - float(value) / 10 * (bottom - top)
    title = ('Completed-patch success by total query cap' if by_queries else
             'Budget replay: recorded response-price subtotals' if view == 'recorded_prefix' else
             'Budget replay: hypothetical repair-prefix cache')
    subtitle = ('Retrospective fixed-trace replay; not observed new runs or budget-aware behavior')
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="title desc">',
             f'<title id="title">{escape(title)}</title>',
             '<desc id="desc">Discrete replay points, ten tasks at every cap. Only submitted final patches within the total per-task cap receive their patch-bound grade. No interpolation. Cache prices, when shown, are hypothetical.</desc>',
             '<rect width="100%" height="100%" fill="#fff"/>',
             '<g font-family="system-ui, sans-serif" fill="#202b33">',
             f'<text x="36" y="35" font-size="23" font-weight="600">{escape(title)}</text>',
             f'<text x="36" y="62" font-size="15">{subtitle}</text>',
             '<text x="36" y="87" font-size="14">Same denominator: 10 tasks. Marker labels = total per-task query cap B.</text>']
    for n in range(11):
        py = y(n)
        parts += [f'<line x1="{left}" y1="{py:.2f}" x2="{right}" y2="{py:.2f}" stroke="#e4e8eb"/>',
                  f'<text x="{left-15}" y="{py+5:.2f}" text-anchor="end" font-size="13">{n}</text>']
    ticks = sorted({p['budget'] for p in rows}) if by_queries else [max_x * i / 5 for i in range(6)]
    for value in ticks:
        px = x(value)
        label = str(value) if by_queries else f'${value:.2f}'
        parts += [f'<line x1="{px:.2f}" y1="{top}" x2="{px:.2f}" y2="{bottom}" stroke="#eef0f2"/>',
                  f'<text x="{px:.2f}" y="{bottom+24}" text-anchor="middle" font-size="13">{label}</text>']
    parts += [f'<path d="M{left},{top} V{bottom} H{right}" fill="none" stroke="#46545f"/>',
              f'<text x="{(left+right)/2}" y="{bottom+52}" text-anchor="middle" font-size="15">' +
              ('Total logical-query cap B per task (all stages combined)' if by_queries else
               'Cohort known response-price subtotal (USD)' if view == 'recorded_prefix' else
               'Cohort modeled response-price subtotal (USD; hypothetical cache)') + '</text>',
              f'<text transform="translate(25 {(top+bottom)/2}) rotate(-90)" text-anchor="middle" font-size="15">Resolved completed patches / 10</text>']
    # Co-located ties retain all point identities in accounting. Combine their
    # cap labels here rather than overprinting indistinguishable text.
    plotted = {}
    for p in rows:
        key = (p['policy'], p['budget'] if by_queries else p['plot_cost_usd'], p['resolved'])
        plotted.setdefault(key, []).append(p)
    # Jitter-free coordinates preserve exact data; offset label positions only.
    for tied in plotted.values():
        p = tied[0]
        px, py = x(p['budget'] if by_queries else p['plot_cost_usd']), y(p['resolved'])
        color = COLORS[p['policy']]
        caps = ','.join(str(t['budget']) for t in tied)
        tip = escape(f"B={caps}; {LABELS[p['policy']]}; {p['resolved']}/10; "

                     f"{p['logical_model_calls']} consumed queries; ${p['plot_cost_usd']:.8f}; "
                     f"frontier={p['frontier']}")
        if p['policy'] == 'baseline_high':
            shape = f'<rect x="{px-5:.2f}" y="{py-5:.2f}" width="10" height="10" fill="{color}"/>'
        elif p['policy'] == 'high_fresh_repair':
            shape = f'<path d="M{px:.2f},{py-7:.2f} L{px+7:.2f},{py+5:.2f} L{px-7:.2f},{py+5:.2f} Z" fill="none" stroke="{color}" stroke-width="2"/>'
        else:
            shape = f'<circle cx="{px:.2f}" cy="{py:.2f}" r="4.5" fill="{color}"/>'
        parts.append(f'<g><title>{tip}</title>{shape}</g>')
        if not by_queries:
            offset = {'baseline': 18, 'baseline_high': -12, 'high_fresh_repair': -11}[p['policy']]
            parts.append(f'<text x="{px+8:.2f}" y="{py+offset:.2f}" font-size="11" fill="{color}">{caps}</text>')
    for i, policy in enumerate(POLICIES):
        lx = 40 + i * 328
        parts += [f'<rect x="{lx}" y="561" width="13" height="13" fill="{COLORS[policy]}"/>',
                  f'<text x="{lx+20}" y="573" font-size="13">{escape(LABELS[policy])}</text>']
    footer = ('Recorded prefixes only; consumed partial stages charged. No invoice or latency estimate.'
              if view == 'recorded_prefix' else
              'Hypothetical cache applies only to consumed repair responses; A/review, outcomes and query counts unchanged.')
    parts += [f'<text x="36" y="609" font-size="13">{footer}</text>',
              '<text x="36" y="634" font-size="13">Unconnected markers: discrete replay samples only; no interpolation or new policy execution claimed.</text>',
              '</g></svg>\n']
    svg = '\n'.join(parts)
    ET.fromstring(svg)
    return svg


def render_results(evidence, grader=None, budgets=BUDGETS, check_expected=True):
    """Render exactly six budget artifacts, with no filesystem side effects."""
    accounting, tasks, policies = build_budget_analysis(evidence, grader, budgets, check_expected)
    return {
        'budget_accounting.json': json.dumps(accounting, default=json_default, ensure_ascii=True,
            sort_keys=True, indent=2, allow_nan=False) + '\n',
        'budget_per_task.csv': csv_text(tasks), 'budget_policies.csv': csv_text(policies),
        'budget_recorded.svg': render_svg('recorded_prefix', policies),
        'budget_cache.svg': render_svg('hypothetical_cache', policies),
        'budget_success_by_queries.svg': render_svg('recorded_prefix', policies, by_queries=True),
    }


def _validate_content(content):
    if set(content) != set(ARTIFACTS) or any(not isinstance(v, str) for v in content.values()):
        raise EvidenceError('Expected exactly the six allowlisted budget artifact filenames and text content')


def publish_results(content, output, *, protected_roots=()):
    """Stage complete budget-only content; atomically replace each owned artifact."""
    _validate_content(content)
    output = validate_output(output, protected_roots)
    for name in ARTIFACTS:
        path = output / name
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise EvidenceError(f'Unsafe budget artifact destination: {name}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='.budget-analysis-', dir=output.parent) as directory:
        staging = Path(directory)
        for name in ARTIFACTS:
            (staging / name).write_text(content[name], encoding='utf-8', newline='')
        output.mkdir(parents=True, exist_ok=True)
        for name in ARTIFACTS:
            os.replace(staging / name, output / name)


def verify_results(content, output):
    """Read-only exact-byte comparison; no temporary directories or file writes."""
    _validate_content(content)
    output = Path(output)
    stale = [name for name in ARTIFACTS if not (output / name).is_file()
             or (output / name).read_bytes() != content[name].encode('utf-8')]
    if stale:
        raise EvidenceError('Missing/stale generated budget results: ' + ', '.join(stale))
