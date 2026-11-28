#!/usr/bin/env python3
"""Generate fixed LaTeX fragments from canonically verified CSVs (stdlib only).

python -I -B tools/render_latex.py [--check | --compile]
--check is read-only and does NOT verify TeX compilation or any PDF.
--compile requires installed pdflatex plus pgfplots/TikZ and the memo's packages;
only a successful two-pass, <=3-page, overflow-free build publishes memo-latex.pdf.
"""
import argparse
import csv
from decimal import Decimal
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))  # Trusted repository only, also under -I.

from study.accounting import EvidenceError
from study.analysis import build_analysis
from study.budgets import BUDGETS, build_budget_analysis
from study.output import csv_text, validate_output

ARTIFACTS = ('budget_curves.tex', 'summary_rows.tex')
POLICIES = ('baseline', 'baseline_high', 'high_fresh_repair')
STYLES = {
    'baseline': ('blue!75!black', '*', 'Default A'),
    'baseline_high': ('red!75!black', 'square*', 'Independent high'),
    'high_fresh_repair': ('green!45!black', 'diamond*', 'Review + repair'),
}
COMPILE_TIMEOUT = 30  # Per pass, no provider/installer/network commands.


def require(condition, message):
    if not condition:
        raise EvidenceError(message)


def repo_path(relative, *, output=False):
    """Fixed repo paths only; refuse symlinks, nonregular files and output aliases."""
    path = REPO / relative
    require(path.is_relative_to(REPO) and '..' not in path.parts, 'Path escapes repository')
    require(all(not p.is_symlink() for p in (path, *path.parents)
                if p.is_relative_to(REPO)), f'Symlink path refused: {relative}')
    require(not path.exists() or path.is_file(), f'Nonregular file refused: {relative}')
    if output:
        validate_output(path, (REPO / 'evidence', REPO / 'provenance',
                               REPO / 'implementation', REPO / 'results'))
        require(not path.exists() or path.stat().st_nlink == 1,
                f'Hardlinked output refused: {relative}')
    return path


def reject_input_links():
    # Canonical reconstruction reads these trees as data, never executes scripts.
    for name in ('evidence', 'provenance'):
        root = REPO / name
        require(not root.is_symlink(), f'Symlink input refused: {name}')
        for directory, dirs, files in os.walk(root, followlinks=False):
            for entry in dirs + files:
                require(not (Path(directory) / entry).is_symlink(),
                        f'Symlink input refused: {Path(directory) / entry}')


def verified_rows():
    """Reconstruct both CSVs in memory, compare bytes, then parse the actual CSVs."""
    paths = {name: repo_path('results/' + name)
             for name in ('policies.csv', 'budget_policies.csv')}
    reject_input_links()
    evidence = REPO / 'evidence'
    canonical = {
        'policies.csv': csv_text(build_analysis(evidence)[2]),
        'budget_policies.csv': csv_text(build_budget_analysis(evidence)[2]),
    }
    tables = {}
    for name, path in paths.items():
        raw = path.read_bytes()
        require(raw == canonical[name].encode('utf-8'),
                f'Unverified/stale results/{name}; run its offline analysis --check')
        tables[name] = list(csv.DictReader(io.StringIO(raw.decode('utf-8'))))
    return tables['policies.csv'], tables['budget_policies.csv']


def selected_rows(policies, budgets):
    """Validate cohort/grid semantics; no arbitrary CSV text is emitted as TeX."""
    require(BUDGETS == (20, 30, 50, 75, 100, 130, 160), 'Unexpected canonical budget grid')
    replay = [r for r in budgets if r['view'] == 'recorded_prefix']
    by_point = {(r['policy'], int(r['budget'])): r for r in replay}
    require(len(replay) == len(by_point) == 21 and
            set(by_point) == {(p, b) for p in POLICIES for b in BUDGETS},
            'Expected exactly seven recorded-prefix points per policy')
    summary_keys = (('normalized100', 'baseline'), ('normalized100', 'baseline_high'),
                    ('normalized100', 'high_fresh_repair'),
                    ('hypothetical_cache', 'high_fresh_repair'))
    summary = []
    for view, policy in summary_keys:
        rows = [r for r in policies if (r['view'], r['policy']) == (view, policy)]
        require(len(rows) == 1, f'Missing/duplicate aggregate row: {view}/{policy}')
        summary.append(rows[0])
    for row in replay + summary:
        require(row['denominator'] == '10' and 0 <= int(row['resolved']) <= 10,
                'Expected resolved counts out of ten tasks')
        cost = Decimal(row['plot_cost_usd'])
        require(cost.is_finite() and Decimal('.2') <= cost <= Decimal('1.4'),
                'Cost outside fixed USD plot range')
        require(int(row['logical_model_calls']) > 0 and row['unknown_response_costs'] == '0',
                'Expected fully priced, nonempty response subtotals')
    # A full review/repair pipeline is NOT the shared total cap B=100 prefix.
    for policy, aggregate in zip(POLICIES, summary):
        full = by_point[policy, BUDGETS[-1]]
        require(all(full[k] == aggregate[k] for k in
                    ('resolved', 'logical_model_calls', 'plot_cost_usd')),
                'Full pipeline disagrees with largest shared-cap replay')
    recorded, modeled = summary[2:]
    require(all(recorded[k] == modeled[k] for k in
                ('resolved', 'logical_model_calls', 'response_cost_usd')) and
            Decimal(modeled['plot_cost_usd']) == Decimal(modeled['modeled_known_cost_subtotal_usd']) and
            Decimal(recorded['plot_cost_usd']) - Decimal(modeled['plot_cost_usd']) ==
            Decimal(modeled['modeled_discount_usd']), 'Modeled cache semantics disagree')
    return by_point, summary


def figure_fragment(points):
    plot_style = r'sharp plot,dotted,thick,mark size=3pt,mark options={solid},'
    parts = [r'% Generated by tools/render_latex.py; do not edit.',
             r'% Recorded-prefix fixed-trace replay, not new runs; markers are discrete samples.',
             r'% Dotted straight connections are visual guides, not new observations or estimated performance.',
             r'% All seven caps retained, including co-located points; no frontier/cache curve.',
             r'\begingroup\small']
    for panel in ('cost', 'queries'):
        parts += [r'\begin{minipage}[t]{0.48\linewidth}', r'\centering',
                  r'\begin{tikzpicture}', r'\begin{axis}[',
                  r'  width=\linewidth,height=52mm,',
                  r'  font=\small,tick label style={font=\small},label style={font=\small},',
                  r'  ymin=0,ymax=10,ytick={0,2,4,6,8,10},',
                  r'  grid=major,grid style={gray!20},scaled x ticks=false,',
                  r'  tick align=outside,enlarge x limits=false,']
        if panel == 'cost':
            parts += [r'  xmin=0.2,xmax=1.4,xtick={0.2,0.4,0.6,0.8,1.0,1.2,1.4},',
                      r'  xlabel={Cohort cost (USD; 10 tasks)},ylabel={Resolved / 10 tasks}', ']']
        else:
            parts += [r'  xmin=10,xmax=170,xtick={20,30,50,75,100,130,160},',
                      r'  xlabel={Per-task total query cap $B$}', ']']
        for policy in POLICIES:
            color, marker, _ = STYLES[policy]
            parts.append(r'\addplot[' + plot_style +
                         f'color={color},mark={marker}' + r'] coordinates {')
            for cap in BUDGETS:
                row = points[policy, cap]
                x = format(Decimal(row['plot_cost_usd']), '.8f') if panel == 'cost' else str(cap)
                parts.append(f"  ({x},{int(row['resolved'])}) % {policy}; B={cap}")
            parts.append('};')
        parts += [r'\end{axis}', r'\end{tikzpicture}', r'\end{minipage}']
        if panel == 'cost':
            parts.append(r'\hfill%')
    parts.append(r'\par\smallskip')
    for index, policy in enumerate(POLICIES):
        color, marker, label = STYLES[policy]
        if index:
            parts.append(r'\quad')
        parts.append(r'\mbox{\tikz[baseline=-0.5ex]{\draw[' + plot_style +
                     f'color={color},mark={marker}' +
                     r'] plot[mark indices={2}] coordinates {(0,0) (0.3,0) (0.6,0)};}\ ' + label + '}')
    parts += [r'\par\endgroup', '']
    return '\n'.join(parts)


def table_fragment(rows):
    labels = ('Default A (100-query A cap)', 'Independent high',
              'Review + repair (full)', 'Review + repair (modeled cache)')
    parts = ['% Generated by tools/render_latex.py; do not edit.',
             '% Four columns: policy & cohort USD subtotal & logical queries & resolved / 10.',
             '% Cache is a modeled price scenario, not an additional execution.']
    for label, row in zip(labels, rows):
        parts.append(f"{label} & {Decimal(row['plot_cost_usd']):.8f} & "
                     f"{int(row['logical_model_calls'])} & {int(row['resolved'])}/10 " + r'\\')
    return '\n'.join(parts) + '\n'


def render_fragments():
    points, summary = selected_rows(*verified_rows())
    return dict(zip(ARTIFACTS, (figure_fragment(points), table_fragment(summary))))


def fragment_paths():
    return {name: repo_path('report/figures/' + name, output=True) for name in ARTIFACTS}


def check_fragments(content, paths):
    stale = [name for name, path in paths.items()
             if not path.is_file() or path.read_bytes() != content[name].encode('utf-8')]
    require(not stale, 'Missing/stale LaTeX fragments: ' + ', '.join(stale))


def publish_fragments(content, paths):
    report = REPO / 'report'
    report.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.latex-fragments-', dir=report) as directory:
        for name in ARTIFACTS:
            (Path(directory) / name).write_text(content[name], encoding='utf-8', newline='')
        (report / 'figures').mkdir(exist_ok=True)
        for name, path in paths.items():
            os.replace(Path(directory) / name, path)


def compile_memo(engine):
    source = repo_path('report/memo.tex')
    require(source.is_file(), 'Missing report/memo.tex; create the LaTeX memo before --compile')
    destination = repo_path('report/memo-latex.pdf', output=True)
    report = REPO / 'report'
    with tempfile.TemporaryDirectory(prefix='.latex-build-', dir=report) as directory:
        build = Path(directory)
        command = [engine, '-no-shell-escape', '-halt-on-error', '-interaction=nonstopmode',
                   '-output-directory=' + str(build), source.name]
        for number in (1, 2):
            result = subprocess.run(command, cwd=report, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding='utf-8', errors='replace',
                                    timeout=COMPILE_TIMEOUT, check=False)
            require(result.returncode == 0,
                    f'pdflatex pass {number} failed:\n{result.stdout[-4000:]}')
        log_path, pdf_path = build / 'memo.log', build / 'memo.pdf'
        require(not log_path.is_symlink() and log_path.is_file(), 'Missing/unsafe TeX log')
        log = log_path.read_text(encoding='utf-8', errors='replace')
        require(not re.search(r'Overfull\s+\\[hv]box\b', log),
                'TeX reports an Overfull hbox/vbox; edit layout before publishing')
        matches = re.findall(r'Output written on\s+.+?\s+\((\d+) pages?\b', log, re.S)
        require(len(matches) == 1 and 1 <= int(matches[0]) <= 3,
                'TeX log must report one completed PDF of at most 3 pages')
        require(not pdf_path.is_symlink() and pdf_path.is_file() and
                pdf_path.read_bytes().startswith(b'%PDF-'), 'Missing/invalid compiled PDF')
        # Revalidate the destination immediately before publishing. memo.pdf is never touched.
        repo_path('report/memo-latex.pdf', output=True)
        os.replace(pdf_path, destination)
    return int(matches[0]), destination


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='Read-only fragment/input byte check; no TeX/PDF check')
    mode.add_argument('--compile', action='store_true', help='Generate fragments, then compile memo.tex twice with pdflatex')
    args = parser.parse_args(argv)
    try:
        engine = shutil.which('pdflatex') if args.compile else None
        require(not args.compile or engine is not None,
                'No pdflatex compiler found in PATH. Install a TeX distribution with '
                'pgfplots/TikZ and the memo packages, then rerun with --compile. '
                'No LaTeX PDF was produced; report/memo.pdf is untouched.')
        paths = fragment_paths()  # Validate every destination before reconstruction/writes.
        content = render_fragments()
        if args.check:
            check_fragments(content, paths)
            print('Checked canonical CSV inputs and 2 LaTeX fragments byte-for-byte; '
                  'LaTeX compilation NOT checked; no PDF inspected.')
        else:
            publish_fragments(content, paths)
            if args.compile:
                pages, destination = compile_memo(engine)
                print(f'Compiled LaTeX in two passes: {pages} pages; no Overfull hbox/vbox; {destination}')
            else:
                print('Generated 2 LaTeX fragments from canonical CSV inputs; '
                      'LaTeX NOT compiled; no PDF produced.')
    except (EvidenceError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print(f'LaTeX rendering error: {exc}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
