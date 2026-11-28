"""Standalone accessible SVG scatterplots; no JavaScript or external assets."""
from html import escape
import textwrap

TITLES = {
    'recorded': 'Recorded response-price subtotals',
    'normalized100': '100-query-normalized response-price subtotals',
    'hypothetical_cache': 'Hypothetical prefix-cache model (100-query normalization)',
}
COLORS = {'baseline': '#155d8b', 'baseline_high': '#287535', 'minimal_fresh': '#7a4097',
          'high_fresh_repair': '#a44712', 'high_history': '#555555'}


def xml(value):
    # Evidence text is untrusted. Escape XML metacharacters and filter characters
    # forbidden by XML 1.0, including controls which html.escape does not remove.
    text = ''.join(c for c in str(value) if c in '\t\n\r' or 0x20 <= ord(c) <= 0xD7FF or
                   0xE000 <= ord(c) <= 0xFFFD or 0x10000 <= ord(c) <= 0x10FFFF)
    return escape(text, quote=True)


def render_svg(view, policies):
    rows = [p for p in policies if p['view'] == view]
    points = [p for p in rows if p['plotted'] and p['resolved'] is not None]
    width, height = 1140, 910
    left, right, top, bottom = 100, 1050, 140, 480
    xmax = max(float(p['plot_cost_usd']) for p in points) * 1.13 if points else 1
    sx = lambda x: left + float(x) / xmax * (right - left)
    sy = lambda n: bottom - n / 10 * (bottom - top)
    title = TITLES[view]
    desc = (title + '. Each point is one observed policy configuration on the same ten tasks. '
            'Costs are known response-price subtotals, not invoices. Invoice amounts, failed-dispatch '
            'billing and end-to-end latency are unknown. Circles with outer rings are the computed '
            'within-view Pareto frontier. No interpolation or synthetic budget points. '
            'High-history review is omitted because its final repair outcome was not observed. '
            + ' '.join(f"{p['label']}: {p['resolved']} of 10 resolved, ${float(p['plot_cost_usd']):.8f}; "
                       f"{p['logical_model_calls']} logical queries; {p['configuration']}." for p in points))
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" aria-labelledby="chart-title chart-desc" lang="en" xml:lang="en">',
           f'<title id="chart-title">{xml(title)}</title>', f'<desc id="chart-desc">{xml(desc)}</desc>',
           '<rect width="100%" height="100%" fill="white"/>',
           '<g font-family="Arial, Helvetica, sans-serif" fill="#18232b">']

    def text(x, y, content, size=15, extra=''):
        out.append(f'<text x="{x}" y="{y}" font-size="{size}" {extra}>{xml(content)}</text>')

    text(35, 38, title, 24, 'font-weight="bold"')
    text(35, 67, 'Ten-task cohort; all points use denominator 10. Configurations have different observed budgets.', 16)
    text(35, 92, 'Subtotals are not invoices. Billing and latency unknown. Outer ring = within-view frontier.', 16)
    text(35, 116, 'Cache view models primary repair only; observed outputs, call counts and outcomes stay fixed.' if view == 'hypothetical_cache'
         else 'Measured response prices only; no hypothetical cache savings in this view.', 15)
    for n in range(0, 11, 2):
        y = sy(n)
        out.append(f'<line x1="{left}" y1="{y:.2f}" x2="{right}" y2="{y:.2f}" stroke="#d4dce2"/>')
        text(left - 15, y + 5, str(n), 15, 'text-anchor="end"')
    for n in range(6):
        cost = xmax * n / 5
        x = sx(cost)
        out.append(f'<line x1="{x:.2f}" y1="{top}" x2="{x:.2f}" y2="{bottom}" stroke="#e1e6eb"/>')
        text(f'{x:.2f}', bottom + 25, f'${cost:.2f}', 15, 'text-anchor="middle"')
    out.append(f'<path d="M {left} {top} V {bottom} H {right}" fill="none" stroke="#18232b" stroke-width="2"/>')
    text((left + right) / 2, bottom + 53,
         'Modeled known response-price subtotal (USD)' if view == 'hypothetical_cache' else 'Known response-price subtotal (USD)',
         17, 'text-anchor="middle"')
    text(29, 325, 'Tasks resolved / 10', 17, 'transform="rotate(-90 29 325)" text-anchor="middle"')
    for index, p in enumerate(points, 1):
        x, y = sx(p['plot_cost_usd']), sy(p['resolved'])
        tooltip = (f"{p['label']}: {p['resolved']}/10; ${float(p['plot_cost_usd']):.8f}; "
                   f"{p['logical_model_calls']} logical queries. {p['configuration']}. Sources: {p['phase_groups']}")
        out.append(f'<g role="img" aria-label="{xml(tooltip)}"><title>{xml(tooltip)}</title>')
        if p['frontier']:
            out.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="15" fill="none" stroke="#18232b" stroke-width="2"/>')
        out.append(f'<circle cx="{x:.2f}" cy="{y:.2f}" r="10" fill="{COLORS[p["policy"]]}" stroke="white" stroke-width="2"/>')
        text(f'{x + 19:.2f}', f'{y - 13:.2f}', str(index), 17, 'font-weight="bold"')
        out.append('</g>')
    text(35, 570, 'Observed configurations (point number; response-price subtotal; logical queries; outcome)', 18, 'font-weight="bold"')
    for index, p in enumerate(points, 1):
        y = 602 + (index - 1) * 59
        text(35, y, f"{index}. {p['label']}  |  ${float(p['plot_cost_usd']):.8f}  |  {p['logical_model_calls']} queries  |  {p['resolved']}/10 resolved", 16, 'font-weight="bold"')
        # Two fixed configuration lines keep standalone SVGs readable without
        # browser wrapping or HTML foreignObject support.
        for line, label in enumerate(textwrap.wrap(p['configuration'], width=153)):
            text(55, y + 21 + 18 * line, label, 13)
    text(35, 851, 'Not plotted: high-history review. Its repair B and final outcome are unobserved; no outcome is invented.', 15)
    text(35, 877, 'Primary repair outcome = 2 changed-patch grades + hash-verified inherited baseline grades, not a full regrade.', 14)
    out.extend(['</g>', '</svg>', ''])
    return '\n'.join(out)
