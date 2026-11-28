# LaTeX final report

The final report source is [memo.tex](memo.tex). It replaces Markdown as the preferred editing/submission source and includes a result table, a review/repair workflow schematic, and a two-panel vector figure:

1. Recorded-prefix cohort response price versus resolved tasks.
2. Resolved tasks versus the per-task **total** shared query cap.

The figure uses discrete markers, distinct shapes/colors and a shared legend. It does not imply interpolation, uncertainty estimates, new experiments or measured cache savings. Both panels retain all seven caps, including co-located points. The table separately labels the hypothetical additional-cache scenario.

## Current build status

**LaTeX compilation and pagination have not been verified.** No `pdflatex`, `lualatex`, `xelatex`, `tectonic` or `latexmk` executable was found in this workspace's PATH or the checked standard installation locations. Nothing was installed or downloaded.

The source uses 10-point body text, A4 with 18-mm margins, and three explicit page sections. These are layout intentions, not a claim that an actual TeX engine has produced exactly three pages. The build command refuses to publish a PDF over three pages or with overfull horizontal/vertical boxes. Visual review remains necessary after compilation, even when those checks pass.

The existing [memo.pdf](memo.pdf) and [memo.md](memo.md) are the **previous text-only report**, not a LaTeX build or a preview of its figures. They are retained unchanged. A successful LaTeX build produces `report/memo-latex.pdf`; that file does not exist until a real compiler succeeds. The old renderer never writes the LaTeX PDF, and the new build never replaces the old PDF.

## Offline data/figure checks

Run from the repository root with an existing Python 3.12+ interpreter:

```bash
# Reconstruct canonical policies in memory and check both generated fragments.
python3 -I -B tools/render_latex.py --check

# Regenerate only the two fixed LaTeX fragments.
python3 -I -B tools/render_latex.py
```

These commands require only Python's standard library. They do not compile TeX, inspect PDF pagination, call a provider, execute archived experiment code or modify evidence/results.

| Generated fragment | Source and meaning |
| --- | --- |
| [figures/budget_curves.tex](figures/budget_curves.tex) | `results/budget_policies.csv`, `recorded_prefix` view, all three policies at caps 20/30/50/75/100/130/160 |
| [figures/summary_rows.tex](figures/summary_rows.tex) | `results/policies.csv`: normalized A, independent high, full normalized review/repair, and the explicitly modeled cache scenario |

Before rendering, both CSVs must match the existing canonical offline reconstruction byte-for-byte. Prices use exact decimals. The full pipeline table row is **739 queries / $1.28979864**, not the cap-100 prefix's **738 / $1.28755817**. Do not edit generated coordinates or rows; change the verified analysis only when its evidence/semantics legitimately change.

## Compile using an already provisioned TeX installation

Prerequisites are `pdflatex` on PATH and the packages used by `memo.tex`: `fontenc`, `geometry`, `amsmath`, `booktabs`, `xcolor`, `pgfplots`/TikZ (PGFPlots compatibility 1.18), and `hyperref`. The document uses the standard `article` class and standard TeX fonts. There is no BibTeX/Biber, image converter, Python plotting library, externalization or shell-escape requirement.

**Provisioning is separate:** this repository does not install TeX, fetch packages or run a network-enabled compiler. Use an appropriately provisioned external host if no local installation is available; do not treat the build command as installation authorization.

```bash
python3 -I -B tools/render_latex.py --check
python3 -I -B tools/render_latex.py --compile
```

Compilation regenerates the verified fragments and invokes the installed `pdflatex` twice, with shell escape disabled and a 30-second limit per pass. Its working directory is `report/`; auxiliary files go into a fresh temporary build directory under that directory and are cleaned up. Only a successful PDF with a reported page count of 1–3 and no `Overfull \hbox`/`Overfull \vbox` is published as `report/memo-latex.pdf`. A failure preserves any previously published PDF and the text-only PDF. Inspect the completed PDF for figure-label overlap, clipped markers, table widths and page breaks before submission. If it exceeds three pages, edit prose/layout rather than shrinking the body font.

For an editor or an existing LaTeX service, open `report/` as the document root, select `memo.tex` as the main file, and preserve the `figures/` subdirectory. No upload is required for offline editing/building, and no upload has been performed. This option is not an authorization to upload private study evidence to another service.

## Interpretation retained

- Independent high generation: **9/10, $1.20039221, 396 queries**; normalized review/repair: **6/10, $1.28979864, 739 queries**.
- Additional modeled repair-cache credit: **$0.01080864**, giving **$1.27899000**, not a new measured run.
- Scoped selected-export known response prices: **$3.94140068 / 1,904 unique response IDs**; actual selected-run API cash charges **$0, user-attested**, not independently invoice-verified.
- Operational timings, a user-reported verbal/private latency waiver, Xarray's source-equivalent unresolved B, incomplete history-repair evidence and fresh-host restrictions remain explicit. The original challenge and all frozen evidence are unchanged.
