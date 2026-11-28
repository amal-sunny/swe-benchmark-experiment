# Counterexample review versus more generation

**Status: reproducible exploratory study with derived, shared-query-budget curves; no new budget-aware model runs.** A local, exploratory study on **10 fixed SWE-bench Lite tasks**, using Mini SWE-agent 2.4.6 and `gemini/gemini-3.5-flash-lite`. No training or fine-tuning.

[Final report — LaTeX](report/memo.tex) · [LaTeX figures/build guide](report/LATEX.md) · [Previous text-only PDF](report/memo.pdf) · [Original challenge](challenge.md) · [Accounting](report/accounting.md) · [Reproduction](implementation/REPRODUCE.md)

The LaTeX source includes a workflow schematic, exact result table and two-panel cost/performance figure generated from verified CSVs. **No TeX compiler is installed locally, so its PDF/pagination remain unverified.** An already provisioned `pdflatex` can build `report/memo-latex.pdf`; the existing `report/memo.pdf` is the previous, verified three-page text-only version, not a LaTeX preview.

## Hypothesis and result

**Hypothesis:** generate a solution **A → fresh-context counterexample review → public reproduction/replay gate → targeted repair with A's solving history retained**. Spend extra compute only when review supplies a concrete reason to repair, rather than continuing every task. The public gate checks reproducibility and evidence structure; it does **not** certify a sound semantic oracle. Native repair submission selects B without a post-submission public-check gate or grade-based fallback.

**Strongest finding is negative:** an independent high-generation baseline solved **9/10** at **$1.20039221 / 396 queries**. The normalized review/repair pipeline solved **6/10** at **$1.28979864 / 739 queries**, or **$1.27899000** under an explicitly hypothetical cache model. More generation won on success, recorded response price, and query count in these observed settings. Fewer queries do not establish lower latency: pacing and execution schedules differ.

| Policy/accounting view | USD | Queries | Resolved / fixed 10 |
| --- | ---: | ---: | ---: |
| Normalized A, 100-query prefix cap | 0.88503415 | 556 | 5 |
| A + eligible fresh high review, no repair | 1.22314509 | 711 | 5 |
| A + eligible fresh high review + primary repair; no hypothetical cache | 1.28979864 | 739 | 6 |
| Same pipeline; hypothetical additional repair-cache credit | 1.27899000 | 739 | 6 |
| Independent high-generation baseline | 1.20039221 | 396 | 9 |

The prefix cap is retrospective, not a fresh capped run. SymPy-18621 and failed scikit-learn-13142 do not finish within 100 calls; no later submissions receive credit. Eight A patches are review-eligible in this normalized policy. Primary repair uses **9 new Django + 19 new Xarray calls**; it does not repay A history as new model calls.

## Read the results without mixing accounting views

- [Recorded-price plot](results/recorded.svg): observed historical policy settings and known recorded response prices, **not invoices**. Selected historical baseline known subtotal is **$1.68695807**; baseline + all nine primary fresh reviews + primary repair is **$2.15681867**. Unsaved failed-dispatch usage and bill-equivalent prices remain unknown; selected-run cash charges are separately user-attested as $0.
- [Normalized plot](results/normalized100.svg): retrospective valid-algorithm comparison, including the 100-call A cap and eight eligible reviews. Excluded infrastructure work remains historical spending; it is not erased or called misconduct.
- [Cache sensitivity plot](results/hypothetical_cache.svg): modeled repair-prefix savings only, kept separate from recorded prices.
- [Per-task results](results/per_task.csv), [policy points](results/policies.csv), and [accounting](results/accounting.json) expose outcomes, usage, call counts and elapsed fields where known. Missing elapsed/price fields mean unknown, not zero.
- [Selected-experiment ledger and timing audit](report/operations.md): **$3.94140068** across **1,904 unique response IDs**, including controls and repeat repair without recharging embedded A history. Actual selected-run model-API cash charges are **$0, user-attested on 2026-11-28**, not independently invoice-verified. Missing failed-request usage and bill-equivalent prices remain unknown. [Run ledger](results/experiment_spend.csv), [operational intervals](results/operational_intervals.csv), and [machine-readable audit](results/operational_audit.json) state sources, coverage and exclusions.

## Retrospective total-query budget curves

[Recorded-prefix cost versus success](results/budget_recorded.svg) · [Cache sensitivity](results/budget_cache.svg) · [Success versus query cap](results/budget_success_by_queries.svg) · [Method and exact source runs](report/budgets.md)

The derived grid uses **20, 30, 50, 75, 100, 130 and 160 total logical queries per task**, shared across A, review and repair. A is capped at 100; review and repair at 30 each. Incomplete review/repair retains completed A but still incurs its consumed response prices. Only completed, patch-linked submissions receive success credit; selection never uses grades. At cap 75, default A solves 4/10, review/repair 5/10, and high generation 9/10. At cap 100, the pipeline spends $1.28755817 for 6/10; its full 101-query Xarray episode does not fit, so it retains A for that task. Full pipeline costs above use the stage caps with enough total allowance.

[Per-task budget replay](results/budget_per_task.csv), [budget policy points](results/budget_policies.csv), and [budget provenance](results/budget_accounting.json) are reconstructed from existing runs, not newly observed experiments. These are **matched logical-query caps, not matched dollar caps or budget-aware prompts**. Original response prices/cache hits are held fixed. Plateaus beyond stage caps do not establish that additional compute is useless. Do not infer capped runtime or verified total metered spending from these curves.

## What the six successes mean

Only the two byte-changed primary repair patches were officially graded. Xarray B has **identical source hunks to A**; its only patch-byte difference is the diff index-line mode `100755` → `100644`, not a demonstrated chmod fix. Its **19 calls / $0.05220589** remain counted, B remains selected, and the official result remains unresolved. See [patch diagnosis](report/operations.md#xarray-ab-source-equivalence-not-reselection). The **6/10** result composes provenance-matched grades for unchanged A patches with the changed B grades; Django adds one success and Xarray does not. It is **not** a fresh full-cohort regrade. Primary repair `repair-fresh-20261125-215551` is distinct from repeat `repair-fresh-20261125-225753`; both use the same 30-query cap, not different budgets. The repeat's Django B is identical and Xarray falls back to A; a synthetic fallback/composition yielding six is not another observed six-success policy or a new official grading result.

The **history-review repair arm is incomplete**: review prices/calls are available, but repair B and the final policy outcome are unobserved (—), not 5/10 or an inferred 6/10. It is not ordinary solver continuation: its handoff explicitly says “do not continue solving, repair, or edit A,” and replaces solver instructions with reviewer instructions. Structural-gate `keep_A` is a pre-repair decision, not the final full-history policy. This control does not establish that reviewer evidence beats ordinary continuation.

## Research context and practical constraints

[Related work and proposed next directions](report/related_work.md) links Self-Refine, Reflexion, CodeT, SWE-Search and Agentless, separating paper findings from our adaptations. Future ideas are proposals for review, not implemented experiments.

Runs used free-tier Gemini under quota limits, pacing and retries, so raw elapsed time confounds algorithmic latency. The [audit](report/operations.md) recovers **20/22 generation bounds, all 31 review/repair phase durations, and 21 grader lifecycle bounds**; these are operational intervals, not provider or full-policy latency, and overlaps are not summed. The latency waiver is **user-reported verbal/private guidance**, without public written proof; the original challenge is unchanged. Infrastructure-only replacement attempts are already excluded from normalized policy costs; consumed model responses and unsuccessful repairs remain counted. See [accounting](report/accounting.md).

[Fresh-host instructions](report/replication.md) and the non-executing `tools/plan_replication.py` cover provisioning, sanitized inputs, both generation arms, fresh manifest bindings, review, repair and grading. They are statically/offline checked, **not live-validated**. The preserved pilot requires **exactly nine eligible seeds**: fresh results outside that shape stop at preflight, including a tenth cap-excluded task. It also requires the preserved four-second pacing policy; never reset an authoritative ledger to satisfy it. Dependency resolution, images and provider compatibility remain external-host validation work.

## Repository map and provenance

- `report/`: memo, accounting, evidence guide, and explicit challenge-delivery gaps.
- `study/`, `tools/`, `results/`: exported study inputs, offline result reconstruction, and derived tables/plots.
- `implementation/legacy/`: preserved experiment implementation and source documentation. Historical status notes can predate later evidence; this README and memo separate the later results from those notes.
- `evidence/`: selected runtime solution/review/repair trajectories, prompts, tool outputs, patches, execution and grading artifacts. See [evidence guide](report/evidence.md) for boundaries.

Original evidence is preserved in its source workspace. Exported paths, redactions, manifests and derived accounting are not replacements for original hashes or raw observations. Selected runtime agent transcripts are included; the implementation-assistant conversation outside the workspace is unavailable here. This is an AI-assisted project, not a claim that no AI was used.

## Offline commands

From this repository's root, using Python 3.12 or newer as `python3` (standard library only):

```bash
python3 -I -B tools/verify_results.py
python3 -I -B tools/analyze_budgets.py --check
python3 -I -B tools/analyze_operations.py --check
python3 -I -B tools/render_latex.py --check
python3 -I -B tools/export_evidence.py --verify
python3 -I -B tools/render_memo.py --check
```

These commands are read-only: they verify aggregate results, retrospective budget results, operational timing/spend outputs, LaTeX figure/table fragments, export hashes/credential scan, and the **previous text-only PDF's** deterministic bytes/layout. The LaTeX check does not compile TeX or verify its pagination. Regenerate data/plots with `tools/analyze.py`, `tools/analyze_budgets.py`, `tools/analyze_operations.py` and `tools/render_latex.py` (each via `python3 -I -B`). With an already installed TeX distribution, `python3 -I -B tools/render_latex.py --compile` builds the separate LaTeX PDF with page/overflow guards. The old `tools/render_memo.py` still renders only the previous Markdown version. See [build details](report/LATEX.md).

The portable export verification passes after redaction hardening; historical frozen-bundle execution remains a separate, unverified operation.

Mini's exported [upstream license](implementation/mini-swe-agent/LICENSE.md) is preserved. The benchmark repository's license is missing from this export; no new license or redistribution rights are asserted. Check upstream terms before redistribution.

Start with the LaTeX source and build guide, then inspect the accounting distinctions before comparing plotted points. Nothing needs to be uploaded to a Library or remote service to edit, build or read the report.
