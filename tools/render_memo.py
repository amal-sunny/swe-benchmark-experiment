#!/usr/bin/env python3
"""Render the three memo sections to deterministic PDF using only the stdlib.

Run with python3 -I -B tools/render_memo.py; --check compares bytes, read-only.
This deliberately supports this memo's prose/table Markdown, not arbitrary HTML.
"""
import argparse
from dataclasses import dataclass
import hashlib
import math
from pathlib import Path
import re
import sys
import textwrap

REPO = Path(__file__).resolve().parents[1]
SOURCE = REPO / 'report' / 'memo.md'
OUTPUT = REPO / 'report' / 'memo.pdf'
PAGE_W, PAGE_H = 595.28, 841.89  # A4 points
MARGIN = 36.0
FONT_SIZE = 10.0
LEADING = 11.5
BODY_TOP, BODY_BOTTOM = 742.0, 64.0  # first/last allowed baseline
MAX_LINES = math.floor((BODY_TOP - BODY_BOTTOM) / LEADING) + 1
COLUMNS = math.floor((PAGE_W - 2 * MARGIN) / (FONT_SIZE * 0.6))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def plain(text):
    # WinAnsi built-in fonts support punctuation; arrows/minus need plain forms.
    text = re.sub(r'\[([^\]]+)\]\(([^)]+)\)', r'\1 [\2]', text)
    text = text.replace('**', '').replace('`', '')
    text = text.translate(str.maketrans({'→': '->', '−': '-', ' ': ' '}))
    text.encode('cp1252')  # Fail rather than silently drop unsupported content.
    return text


def table_lines(rows):
    cells = [[plain(cell.strip()) for cell in row.strip().strip('|').split('|')]
             for row in rows]
    cells = [row for row in cells if not all(re.fullmatch(r':?-+:?', c) for c in row)]
    require(bool(cells), 'Empty table')
    require(all(len(row) == len(cells[0]) for row in cells), 'Ragged table')
    widths = [max(len(row[i]) for row in cells) for i in range(len(cells[0]))]
    lines = [' | '.join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip()
             for row in cells]
    lines.insert(1, '-+-'.join('-' * width for width in widths))
    require(all(len(line) <= COLUMNS for line in lines), 'Table exceeds printable width')
    return lines


def flow(text):
    lines = []
    blocks = re.split(r'\n\s*\n', text.strip())
    for block in blocks:
        if lines:
            lines.append('')
        rows = block.splitlines()
        if all(row.startswith('|') for row in rows):
            lines.extend(table_lines(rows))
        else:
            require(not re.search(r'<[^>]+>', block), 'Unexpected HTML in memo body')
            require(not any(row.startswith('#') for row in rows), 'Unexpected heading')
            paragraph = plain(' '.join(row.strip() for row in rows))
            lines.extend(textwrap.wrap(paragraph, width=COLUMNS, break_long_words=True,
                                       break_on_hyphens=False))
    return lines


@dataclass(frozen=True)
class TextLine:
    text: str
    x: float
    y: float
    size: float = FONT_SIZE
    bold: bool = False


def layout(source):
    source = re.sub(r'<style>.*?</style>', '', source, flags=re.S)
    chunks = re.split(r'\s*<div class="page-break"></div>\s*', source)
    require(len(chunks) == 3, 'Memo must have exactly three explicit page sections')
    first = chunks[0].splitlines()
    require(first[0].startswith('# '), 'Missing document title')
    title = plain(first[0][2:])
    chunks[0] = '\n'.join(first[1:]).strip()
    pages, counts = [], []
    for number, chunk in enumerate(chunks, 1):
        match = re.fullmatch(r'## Page (\d) of 3 — ([^\n]+)\n+(.*)', chunk.strip(), re.S)
        require(match is not None and int(match[1]) == number, 'Page heading/order mismatch')
        body = flow(match[3])
        require(len(body) <= MAX_LINES,
                f'Page {number}: {len(body)} body lines exceed {MAX_LINES}; edit prose, not font size')
        counts.append(len(body))
        lines = [TextLine('RESEARCH MEMO | INFERENCE-TIME COMPUTE', MARGIN, 812, 9, True),
                 TextLine(title, MARGIN, 788, 12, True),
                 TextLine(plain(match[2]), MARGIN, 766, 10, True)]
        lines += [TextLine(text, MARGIN, BODY_TOP - i * LEADING)
                  for i, text in enumerate(body) if text]
        lines += [TextLine('Local exploratory study | Recorded prices are not invoices', MARGIN, 36, 9),
                  TextLine(f'{number} / 3', PAGE_W - MARGIN - 27, 36, 9)]
        for line in lines:
            require(line.size >= 8.5, 'Font size below 8.5pt')
            require(line.x >= MARGIN and
                    line.x + len(line.text) * line.size * 0.6 <= PAGE_W - MARGIN + 0.001,
                    f'Page {number}: line exceeds printable width: {line.text}')
            # Courier ascent/descent fit within this conservative full-em box.
            require(line.y - line.size * 0.25 >= 24 and
                    line.y + line.size <= PAGE_H - 18,
                    f'Page {number}: text exceeds vertical page bounds')
        require(not body or BODY_TOP - (len(body) - 1) * LEADING >= BODY_BOTTOM,
                f'Page {number}: body exceeds its baseline region')
        pages.append(lines)
    return pages, counts


def literal(text):
    # ASCII PDF literal with octal WinAnsi escapes: stable and no delimiter leaks.
    return ''.join(chr(c) if 32 <= c <= 126 and c not in (40, 41, 92)
                   else '\\%03o' % c for c in text.encode('cp1252'))


def make_pdf(pages):
    require(len(pages) == 3, 'PDF must contain exactly three pages')
    objects = [b'<< /Type /Catalog /Pages 2 0 R >>',
               b'<< /Type /Pages /Kids [5 0 R 7 0 R 9 0 R] /Count 3 >>',
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>',
               b'<< /Type /Font /Subtype /Type1 /BaseFont /Courier-Bold /Encoding /WinAnsiEncoding >>']
    for number, lines in enumerate(pages):
        stream_id = 6 + number * 2
        page = (f'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] '
                f'/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {stream_id} 0 R >>')
        objects.append(page.encode('ascii'))
        commands = [f'0.65 G 0.4 w {MARGIN} 800 m {PAGE_W - MARGIN} 800 l S', '0 g']
        for line in lines:
            font = 'F2' if line.bold else 'F1'
            commands.append(f'BT /{font} {line.size:g} Tf 1 0 0 1 {line.x:g} {line.y:g} Tm '
                            f'({literal(line.text)}) Tj ET')
        stream = ('\n'.join(commands) + '\n').encode('ascii')
        objects.append(f'<< /Length {len(stream)} >>\nstream\n'.encode('ascii') + stream + b'endstream')
    pdf = bytearray(b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n')
    offsets = [0]
    for index, obj in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf.extend(f'{index} 0 obj\n'.encode('ascii') + obj + b'\nendobj\n')
    xref = len(pdf)
    pdf.extend(f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode('ascii'))
    for offset in offsets[1:]:
        pdf.extend(f'{offset:010d} 00000 n \n'.encode('ascii'))
    pdf.extend((f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\n'
                f'startxref\n{xref}\n%%EOF\n').encode('ascii'))
    validate_pdf(bytes(pdf))
    return bytes(pdf)


def validate_pdf(pdf):
    """Check this writer's xref, object/stream boundaries and page tree, offline."""
    require(pdf.startswith(b'%PDF-1.4\n'), 'Invalid PDF header')
    tail = re.search(rb'startxref\n(\d+)\n%%EOF\n\Z', pdf)
    require(tail is not None, 'Missing PDF trailer')
    xref = int(tail[1])
    rows = pdf[xref:].splitlines()
    require(rows[:2] == [b'xref', b'0 11'], 'Invalid xref offset/size')
    require(rows[2] == b'0000000000 65535 f ', 'Invalid free xref entry')
    require(b'/Size 11 /Root 1 0 R' in pdf[xref:], 'Invalid trailer references')
    offsets = [int(row[:10]) for row in rows[3:13]]
    require(offsets == sorted(set(offsets)) and len(offsets) == 10, 'Invalid object offsets')
    objects = []
    for index, (start, end) in enumerate(zip(offsets, offsets[1:] + [xref]), 1):
        obj = pdf[start:end]
        require(obj.startswith(f'{index} 0 obj\n'.encode('ascii')) and obj.endswith(b'\nendobj\n'),
                'Invalid xref object boundary')
        objects.append(obj)
    require(b'/Pages 2 0 R' in objects[0] and
            b'/Kids [5 0 R 7 0 R 9 0 R] /Count 3' in objects[1], 'Invalid page tree')
    require(sum(bool(re.search(rb'/Type /Page\b', obj)) for obj in objects) == 3,
            'PDF page count must be three')
    for page_id, stream_id in ((5, 6), (7, 8), (9, 10)):
        require(f'/Contents {stream_id} 0 R'.encode('ascii') in objects[page_id - 1],
                'Invalid page content reference')
        obj = objects[stream_id - 1]
        match = re.search(rb'/Length (\d+) >>\nstream\n', obj)
        require(match is not None, 'Missing content stream')
        require(obj[match.end() + int(match[1]):] == b'endstream\nendobj\n',
                'Invalid stream byte length')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Compare existing PDF bytes; do not write')
    args = parser.parse_args()
    try:
        pages, counts = layout(SOURCE.read_text(encoding='utf-8'))
        pdf = make_pdf(pages)
        if args.check:
            require(OUTPUT.read_bytes() == pdf, 'PDF differs; regenerate with tools/render_memo.py')
        else:
            OUTPUT.write_bytes(pdf)
    except (OSError, ValueError) as exc:
        print(f'memo rendering error: {exc}', file=sys.stderr)
        return 1
    print(f'{"Verified" if args.check else "Generated"} {OUTPUT}: 3 A4 pages; '
          f'body lines {counts}/{MAX_LINES}; body font {FONT_SIZE:g}pt; '
          f'{COLUMNS} columns x {FONT_SIZE * 0.6:g}pt <= {PAGE_W - 2 * MARGIN:g}pt; '
          f'xref/stream/layout checks passed; sha256={hashlib.sha256(pdf).hexdigest()}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
