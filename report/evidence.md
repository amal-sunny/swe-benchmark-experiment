# Evidence guide and delivery boundaries

This repository is a local export of an exploratory study, not a new experiment. Start from `results/per_task.csv`, `results/policies.csv` and `results/accounting.json`, then follow `provenance/export-manifest.json` and source-relative artifact references into `evidence/`. The manifest records original and export hashes, byte-identity status and redactions. The original source workspace is retained; no historical source or evidence is replaced by these documents.

## What to inspect

| Claim | Relevant artifact types |
| --- | --- |
| Fixed cohort and runtime inputs | `cohort.json`, dataset revision/base commits, prepared-input manifests, frozen profile and policy |
| A submission and original outcome | Native solution trajectory, submitted patch, baseline evaluation prediction/report, patch hashes |
| Review instruction and context | Frozen review mode/settings, review trajectory with system/task prompts and tool exchanges, source/policy hashes |
| Candidate reproduction | `candidate.json`, `checks.json`, `replays.json`, reproduction script, public citation and restored-A observations |
| Sparse repair routing | Frozen review execution, repair manifest/policy, eligible/skip task lists and query cap |
| Primary changed B outcomes | `repair-fresh-20261125-215551` selection, changed predictions, submitted patches, native repair trajectories, official B reports and composed result |
| Repeat versus primary | `repair-fresh-20261125-225753` selection/patch hashes; do not attribute a new official grade or a new budget |
| Independent high-generation result | `a-high100` through `e-high100` run exports and `grade-baseline-high-20261126-214154` official reports |
| Cost, calls and timing | `results/experiment_spend.csv`, `results/operational_intervals.csv`, `results/operational_audit.json`, per-task accounting and saved dispatch/usage metadata |
| Cash charges and waiver status | `report/operator_attestations.json`: dated user declaration, separate from frozen evidence and not independent provider/public verification |
| Xarray source-equivalent B | Audit JSON binds A/B hashes, identical source hunks, index-line mode difference, public assertion observation and official unresolved B grade |

Filenames inside exported bundles can be source-relative or relocated. Use the repository's generated manifests rather than assuming an old absolute path exists on a new machine. A stale historical README status such as “not live validated” reflects its writing date; the later selected execution/grading artifacts support the results reported here.

## Original evidence versus export derivatives

- **Original evidence:** frozen experiment inputs, trajectories, patches, execution outputs and grade artifacts in the original workspace. Preserve their bytes and provenance. Original uncommitted source is still source evidence; an export does not retroactively turn it into a historical committed revision or erase its attribution.
- **Exported copies/derivatives:** selected files, path-portable inventories and any explicitly redacted transcript or metadata view. A redacted or relocated file has its own hash and must not be presented as byte-identical to a differently hashed original. Historical source-bound bundles may deliberately fail when relocated; do not edit their hashes to make execution succeed.
- **Derived analysis:** per-task/policy CSVs, normalized DNF/eligibility decisions, composed grades, accounting summaries and SVGs. They are computed interpretations, not newly observed provider responses or fresh official grading runs. The history-review repair arm is incomplete: its final outcome is null/— and it is not plotted. Structural-gate `keep_A` is only pre-repair, not the final full-history policy; no A-only or synthetic fallback is an observed six-success result.
- **Models/proposals:** extra repair-cache credit, budget-matched replications and the two-week plan. These are not recorded spend, additional benchmark successes or completed experiments.

Inspect the export inventories to see which files are copies and which are derived/redacted. Gold/test-bearing grader material belongs outside solver and reviewer runtime inputs. It is not needed in the memo, and no gold bodies are reproduced here.

## Transcript coverage and privacy

Selected runtime **solution, review and repair** agent transcripts are included in `evidence/`, with prompts, tool calls/results, code-change/submission evidence, experiment outputs and routing decisions where available. They are selected study evidence, not a claim to include every exploratory conversation. Credentials, environment secrets and unrelated personal information must not appear in an export.

The implementation-assistant conversation stored outside the workspace is unavailable for this package. Do not describe its absence as “no AI used” or claim every implementation decision is documented by runtime transcripts. The challenge encourages AI tools; this limitation is about evidence coverage.

## Challenge-delivery checklist

The verbatim challenge is `challenge.md`.

| Required item | Repository delivery | Boundary or gap |
| --- | --- | --- |
| Reproducible ten-task benchmark | Pinned cohort and preserved implementation | Feasibility-selected, seven-repository exploratory cohort; not representative |
| Specific inference-time hypothesis and baseline | README and memo; A, review variants, sparse repair, independent high generation | Effort/context/source/budget differences confound causal comparison |
| Implementation and instructions | Preserved source, [fresh-host recipe](replication.md) and offline plan/check tool | Not live-validated; missing historical SDK lock and external image/provider state remain. Preserved pilot requires exactly nine eligible seeds; preflight rejects cap-excluded tenth tasks rather than dropping them |
| Per-task outcomes, tokens, prices, latency, calls | Per-task accounting plus [operational audit](operations.md): 20/22 generation bounds, 31 phase durations and 21 grader lifecycle bounds | Operational intervals, not intrinsic speed, provider latency or budget-prefix runtime; no summing overlaps. Waiver is user-reported verbal/private guidance, not public written proof; original challenge preserved |
| Cost–performance Pareto curves | [Shared-budget prefix prices](../results/budget_recorded.svg), [cache sensitivity](../results/budget_cache.svg), [success versus cap](../results/budget_success_by_queries.svg); original aggregate plots retained | Seven total-query caps derived from existing traces; not newly executed budget-aware or matched-dollar experiments. See [method/source runs](budgets.md) |
| At most $100 metered inference spend | [Scoped ledger](operations.md): $3.94140068 known bill-equivalent response prices including controls/repeat; actual selected-run API cash charges **$0, user-attested** | Explicit 18-run export boundary, not a whole-account invoice audit; missing failed usage/prices remain unknown; unselected campaigns and host/grader compute outside scope. No financial-hard-guard requirement is inferred |
| Memo, maximum three pages | [Final LaTeX source](memo.tex), [figure/build guide](LATEX.md); [previous text-only PDF](memo.pdf) retained | LaTeX targets three pages but no local compiler is installed: compilation/pagination unverified. Guarded `tools/render_latex.py --compile` requires existing TeX, rejects >3 pages/overfull boxes and publishes a separate PDF. Previous text-only PDF remains verified at three pages; it is not a LaTeX preview |
| Relevant agent trajectories | Selected runtime solution/review/repair logs and associated patches/output | Implementation-assistant conversation unavailable outside workspace |
| Research limitation, cheapest falsification, next two weeks | Memo page 3 | Proposed experiments explicitly not run |

For audit, first check patch identity and grade composition, then price coverage and normalization, then candidate-oracle validity. This order prevents an attractive plot from substituting for evidence.
