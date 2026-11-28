# Preparing the LaTeX report

The current research source is [memo.tex](memo.tex). It includes a TikZ block diagram of the workflow, a result table, and two cost/performance panels. Build and inspect the PDF with an existing TeX installation before submission.

## Build the supplied report directly

Use `report/` as the document root, with `memo.tex` as the main file and the `figures/` subdirectory alongside it. The supplied fragments already contain the table values and plot coordinates; **no Python extraction step is required to compile the paper**.

With an existing TeX installation, run the following from `report/`:

```bash
pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode -jobname=memo-latex memo.tex
pdflatex -no-shell-escape -halt-on-error -interaction=nonstopmode -jobname=memo-latex memo.tex
```

This writes `memo-latex.pdf` and its auxiliary files. The separate job name preserves the previous text-only `memo.pdf`; that older PDF is not a rendering of the current LaTeX source. An existing LaTeX editor can use the same main file and included fragments without running these commands manually. No upload or installation has been performed.

The document uses the standard `article` class and `fontenc`, `geometry`, `amsmath`, `booktabs`, `xcolor`, `pgfplots`/TikZ (compatibility 1.18), and `hyperref`. There is no BibTeX/Biber, image converter or shell-escape requirement.

The layout targets **three A4 pages at 10-point body size**. It has not been compiled or visually checked in this workspace. Check the page count, table width, axis labels and page breaks before submission; edit prose/layout rather than shrinking the body font if needed. The manual commands above do not enforce the page limit.

## Included figures and table

| Fragment | Content |
| --- | --- |
| [figures/budget_curves.tex](figures/budget_curves.tex) | Cohort response price versus successes; successes versus per-task shared total query cap |
| [figures/summary_rows.tex](figures/summary_rows.tex) | Default A, independent high generation, full review/repair and the separately labeled cache scenario |

The panels show sampled points at 20/30/50/75/100/130/160 queries with dotted connecting curves as visual guides. The guides add no measurements and do not estimate smooth performance between caps. Review/repair uses filled diamond markers. All samples use ten tasks; co-located points remain. The modeled cache row is not included as another observed curve. Retain these distinctions when redrawing the figures.

## Optional maintenance tools

These are conveniences for regenerating the supplied fragments, not part of the research contribution or a prerequisite for building the report. From the repository root with Python 3.12+:

```bash
# Read-only consistency check of the included table/figure values.
python3 -I -B tools/render_latex.py --check

# Regenerate the two fixed fragments from the existing study results.
python3 -I -B tools/render_latex.py

# Optional two-pass build with an ALREADY installed pdflatex.
python3 -I -B tools/render_latex.py --compile
```

The maintenance tool compares the source CSVs with the study's canonical analysis before rendering, uses exact decimal prices, and keeps the 739-query full pipeline separate from its 738-query cap-100 prefix. Check mode does not compile TeX or verify a PDF. Compile mode disables shell escape, limits each pass to 30 seconds, uses a temporary auxiliary directory, and publishes `report/memo-latex.pdf` only after a successful build reporting at most three pages and no overfull boxes. It does not install or download TeX packages. Visual inspection is still needed.

See [analysis choices](analysis_choices.md) for the scientific interpretation of caps, selective routing, cost normalization and cache sensitivity, rather than the mechanics of generating this document.
