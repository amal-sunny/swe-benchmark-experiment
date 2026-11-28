# Supporting evidence and traceability

The [research report](memo.tex) and [results](../results/per_task.csv) are the main account of the experiments. This appendix is for readers checking a particular outcome, source artifact or packaging decision. [Analysis choices](analysis_choices.md) explains why we clamp trajectories and normalize costs; this document explains where the supporting observations live.

`provenance/` records the source-to-export history: original/export file hashes, retained-material inventories, redactions and omissions. It is a traceability appendix, not another experiment or the study's contribution. Original source evidence is retained separately; the packaged copies and supporting analyses do not replace it.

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
| Independent high-generation result | `export-baseline-high-steps100-001`, the five full source-run IDs in [the source list](budgets.md#sources-exactly-which-runs), and `grade-baseline-high-20261126-214154` official reports |
| Cost, calls and timing | `results/experiment_spend.csv`, `results/operational_intervals.csv`, `results/operational_audit.json`, per-task accounting and saved dispatch/usage metadata |
| Free access, accurate rates and latency waiver | `report/operator_attestations.json`: dated record of the access terms, response rates and verbal/private waiver |
| Xarray source-equivalent B | Audit JSON binds A/B hashes, identical source hunks, index-line mode difference, public assertion observation and official unresolved B grade |

Filenames inside exported bundles can be source-relative or relocated. Use the repository's generated manifests rather than assuming an old absolute path exists on a new machine. A stale historical README status such as “not live validated” reflects its writing date; the later selected execution/grading artifacts support the results reported here.

## Original evidence versus export derivatives

- **Original evidence:** frozen experiment inputs, trajectories, patches, execution outputs and grade artifacts in the original workspace. Preserve their bytes and provenance. Original uncommitted source is still source evidence; an export does not retroactively turn it into a historical committed revision or erase its attribution.
- **Exported copies/derivatives:** selected files, path-portable inventories and any explicitly redacted transcript or metadata view. A redacted or relocated file has its own hash and must not be presented as byte-identical to a differently hashed original. Historical source-bound bundles may deliberately fail when relocated; do not edit their hashes to make execution succeed.
- **Derived analysis:** per-task/policy CSVs, normalized DNF/eligibility decisions, composed grades, accounting summaries and SVGs. They are computed interpretations, not newly observed provider responses or fresh official grading runs. The history-review repair arm is incomplete: its final outcome is null/— and it is not plotted. Structural-gate `keep_A` is only pre-repair, not the final full-history policy; no A-only or synthetic fallback is an observed six-success result.
- **Models/proposals:** extra repair-cache credit, budget-matched replications and the two-week plan. These are not recorded spend, additional benchmark successes or completed experiments.

Inspect the export inventories to see which files are copies and which are derived/redacted. Gold/test-bearing grader material belongs outside solver and reviewer runtime inputs. It is not needed in the memo, and no gold bodies are reproduced here.

## Runtime records and privacy

Selected runtime **solution, review and repair** agent transcripts are included in `evidence/`, with prompts, tool calls/results, code-change/submission evidence, experiment outputs and routing decisions. Together with the source and [reproduction instructions](../implementation/REPRODUCE.md), these records support recomputing the analysis, repeating the experiment or restarting it in a new workspace. Credentials, environment secrets and unrelated personal information are excluded from the export.

## Challenge-delivery checklist

The verbatim challenge is `challenge.md`.

| Required item | Repository delivery | Method or reproduction notes |
| --- | --- | --- |
| Reproducible ten-task benchmark | Pinned cohort and preserved implementation | A small sample that seemed feasible based on past results, spanning seven repositories |
| Specific inference-time hypothesis and baseline | README and memo; A, review variants, sparse repair, independent high generation | Effort/context/source/budget differences limit causal attribution |
| Implementation and instructions | Preserved source, [fresh-host recipe](replication.md) and offline plan/check tool | External dependencies and images must be prepared on the execution host. The preserved pilot requires exactly nine eligible seeds; preflight rejects cap-excluded tenth tasks rather than dropping them |
| Per-task outcomes, tokens, prices and calls | [Per-task results](../results/per_task.csv) and [accounting](accounting.md) | Latency analysis is omitted because severe provider limits, pacing, retries, tool execution and environment setup confound comparisons. The requirement was waived through verbal/private guidance |
| Cost–performance Pareto curves | [Shared-budget prefix prices](../results/budget_recorded.svg), [cache sensitivity](../results/budget_cache.svg), [success versus cap](../results/budget_success_by_queries.svg); original aggregate plots retained | Seven total-query caps derived from existing traces. In the current LaTeX plots, dotted curves are visual guides between sampled points, not additional measurements, and review/repair uses filled diamonds. See [method/source runs](budgets.md) |
| Broad $100 inference-budget guideline | [Recorded response-price ledger](operations.md): **$3.94** including controls/repeat; actual API cash charges **$0.00** under free access | Far below the broad guideline; [accounting](accounting.md) defines the analysis scope |
| Memo, maximum three pages | [Current LaTeX source](memo.tex), [figure/build guide](LATEX.md); [previous text-only PDF](memo.pdf) retained | The source targets three pages; compilation and pagination remain to be checked with an existing TeX installation. The previous PDF is not a rendering of the current source |
| Relevant agent trajectories | Runtime solution/review/repair logs and associated patches/output | Linked by source manifests to submitted patches and outcomes |
| Research limitation, cheapest falsification, next two weeks | Memo page 3 | Proposed experiments have not been run |

For audit, first check patch identity and grade composition, then price coverage and normalization, then candidate-oracle validity. This order prevents an attractive plot from substituting for evidence.
