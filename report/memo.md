# Research memo — counterexample review versus more generation

<style>
@media print {
  @page { size: A4; margin: 17mm; }
  body { font: 10pt/1.25 sans-serif; }
  .page-break { break-before: page; page-break-before: always; }
  h1 { font-size: 16pt; } h2 { font-size: 12pt; }
  table { font-size: 9pt; border-collapse: collapse; }
  th, td { padding: 3px 6px; text-align: left; }
}
</style>

## Page 1 of 3 — question, method, evidence

**Research question.** Can fresh-context fault discovery allocate extra coding-agent compute better than simply spending more on generation? Our hypothesis is **A → fresh counterexample review → public replay gate → sparse repair retaining A's solving history**. Review should break the solver's commitment to A; retaining history during repair should avoid rediscovering the original solution. No model is trained.

**Benchmark.** We use ten fixed tasks from `SWE-bench/SWE-bench_Lite`, `test`, revision `b0dde1093fe417d83b7184254edf8199c1f0dff5`, across seven repositories. This is an allowed alternative to DeepSWE: public issues and pinned base commits can be isolated from gold material, Mini has a native task runner, and the official Docker evaluation offers objective patch scoring without building a new correctness oracle. Historical feasibility/cost and cross-model disagreement informed selection; this is not a representative random sample or a Gemini-calibrated difficulty estimate. The small cohort makes repeated, inexpensive comparisons possible, not population-level claims.

**Implementation.** Mini SWE-agent **2.4.6**, commit `04d809ceab9df28f9adaed044884180159172930`, uses `gemini/gemini-3.5-flash-lite`. Solvers/reviewers receive the public issue, repository and allowed history, not gold patches or hidden grading tests. Fresh review receives A without its solving history; history review receives reviewer instructions plus validated nonterminal A history, **not ordinary solver continuation**. Review proposals include a public-contract citation, reproduction script and two independent replays against restored A. This gate establishes structural reproducibility, not truth of the expectation. Only routed tasks receive bounded native repair; repair retains original A solving history plus candidate evidence. Changed native B submissions are selected without post-submission public checks; grades never revert B to A.

**Denominator and grading.** All ten tasks remain in every success rate. Historical A resolved **5/10**. Primary `repair-fresh-20261125-215551` uses **9** new Django-11001 and **19** Xarray-4094 calls. Only two byte-changed B patches were officially graded: Django resolves, Xarray does not. Xarray B is source-equivalent to A: only the diff index-line mode differs (100755 to 100644), not its source hunks. Its $0.05220589 remains counted and B selected; this is not a demonstrated chmod repair. The **6/10** composes unchanged-A grades with B grades, not a full-cohort regrade. Repeat `225753` has the same 30-call cap; identical Django B/fallback Xarray A is not another observed six-success policy or separately graded result.

**Controls.** On the eight normalized eligible tasks, folder-labelled minimal/default fresh review costs **$0.18311939 / 143 calls**, finds no candidates and retains A at **5/10**. “Minimal” uses the provider default, per the experimenter's configuration, rather than an explicit reasoning override; it does not mean thinking is disabled. History review costs **$0.20800649 / 73 calls** and submits a Django candidate, but repair B and the final policy outcome are unobserved: this arm is incomplete. Structural-gate `keep_A` is pre-repair, not the final full-history policy; no A-only or synthetic fallback supplies an observed five or six. Fresh high review costs **$0.33811094 / 155 calls**, routes two tasks and enables the one net gain. These observations do not isolate the effects of context, effort, source changes and budget.

**Research lineage.** Self-Refine (arXiv:2303.17651) motivates iterative critique/refinement; Reflexion (arXiv:2303.11366) motivates feedback-conditioned retries without weight updates. Our adaptation separates fresh-context fault discovery from history-retaining repair and requires public replay evidence. This motivates the direction, not a claim of causal superiority or a direct replication. See `report/related_work.md` for verified sources and unimplemented research options.

<div class="page-break"></div>

## Page 2 of 3 — costs, frontier, strongest negative finding

**Retrospective shared-query grid.** Each task receives total allowance B; A can use at most 100 queries, review 30 and repair 30, all from B. If A does not submit, mark DNF. Incomplete review/repair retains submitted A, while every consumed response remains priced. Only a completed B can replace A, regardless of grade. Recorded prompts, responses and prices are held fixed; no new model or grading runs were performed.

| B | Default A USD / solved | High USD / solved | Review+repair USD / solved |
| --- | ---: | ---: | ---: |
| 20 | 0.28881455 / 0 | 0.50905489 / 0 | 0.28881455 / 0 |
| 30 | 0.44821998 / 1 | 0.84111976 / 2 | 0.45727329 / 1 |
| 50 | 0.64786365 / 4 | 1.18215647 / 6 | 0.80846426 / 4 |
| 75 | 0.79486857 / 4 | 1.20039221 / 9 | 1.11003947 / 5 |
| 100 | 0.88503415 / 5 | 1.20039221 / 9 | 1.28755817 / 6 |
| 130,160 | 0.88503415 / 5 | 1.20039221 / 9 | 1.28979864 / 6 |

All solved counts are out of ten; prices total ten tasks. Django's recovery fits at 64 queries (27 A + 28 review + 9 repair). Xarray's submitted B needs 101 (63 + 19 + 19); at B=100 only 18 repair queries fit, so A remains selected. Its A and B are both unresolved. Full-pipeline aggregate prices above therefore differ from B=100 by $0.00224047.

**Frontier and resource choice.** Across the supplied grid, positive-success frontier points are default A at B=30/50/100 and high generation at B=50/75; larger-cap ties remain. Review/repair is dominated or tied. Choose A at B=50 for four successes at $0.64786365, or high generation at B=75 for nine at $1.20039221 when that spending is available. High's B=50-to-75 increase adds three submitted successes for $0.01823574; A's B=50-to-75 increase adds none. These are discrete submission boundaries, not smooth returns or guaranteed dollar ceilings. The zero-success B=20 frontier is only relative to this grid; doing nothing would cost less. Stage-cap plateaus do not prove arbitrary extra compute is useless.

**Price and cash scopes.** Curves use matched query caps, not matched dollars or new budget-aware runs. Historical A is $1.68695807; nine fresh reviews plus repair $2.15681867. The selected-experiment ledger adds controls/repeat: **$3.94140068 / 1,904 unique responses**, excluding repeated A history. Actual selected-run API charges are **$0, user-attested 2026-11-28**, with accurate bill-equivalent rates, not an invoice audit. Failed sklearn has 438 prices/439 calls; two missing initial trajectories and unsaved failed usage/prices remain unknown. Unselected campaigns and host/grader compute are outside scope. See `report/operations.md`.

**Cache sensitivity, not measured savings.** `results/budget_cache.svg` discounts only consumed repair responses. Reusable full final-A input is 7,498 tokens for Django and 27,210 for Xarray. With aligned leading cache, additional hits are `H=min(max(0,E-C),uncached_input)`. At $0.30/$0.03/$2.50 per million uncached-input/cached-input/output tokens, the full-pipeline credit is $0.01080864: repair becomes $0.05584491, pipeline $1.27899000 at B=160, versus $1.28979864 without the model. Outcomes and 739 queries are unchanged. Token overlap, cache eligibility and billing savings are not independently observed. See `report/budgets.md` for exact source runs, stage accounting and provenance.

<div class="page-break"></div>

## Page 3 of 3 — limitations, falsification, next two weeks

**Biggest limitation: expensive, weakly verified review on a tiny, repeatedly inspected cohort.** Fresh high review spends $0.33811094 before $0.06665355 of repair for one gain. Detection cost exceeds repair cost by about five times. Default review yields no candidates; history review's final repair outcome is unobserved. One history Django proposal identifies the same `get_extra_select` omission but asserts a forbidden substring across the whole SQL statement, incorrectly rejecting legitimate CASE text. The fresh proposal instead checks that the first extra SELECT expression does not start with `then`. A repeated failure is not a sound oracle; the two proposals are not two independent defect discoveries. Official Django success confirms the selected patch's benchmark outcome, not every reviewer assertion.

**Confounding and reliability.** Tasks were feasibility-selected; settings evolved after repeated cohort inspection. Runs differ in effort/prompts; retrospective caps equalize queries, not behavior or dollars. No causal context/effort claim follows. Normalization does not erase historical work; caching is hypothetical; repeat `225753` is not a new budget point. Ten selected tasks and one net gain do not justify broad generalization.

**Operational timing, not speed.** Logs recover **20/22** generation dispatch-to-save bounds, all **31** saved review/repair phase durations and **21** grader lifecycle bounds. CSV/JSON source coordinates and missing reasons are in `results/operational_*`; overlapping intervals are not summed. Free-tier pacing/retries confound intrinsic speed; neither provider latency, budget-prefix runtime nor whole-policy wall time is established. The latency waiver is user-reported verbal/private guidance, not public written proof; original challenge text is preserved. Returned errors, incomplete work and unsuccessful repairs remain priced.

**Cheapest disproof, not yet run.** With zero new model calls, replay the frozen public checks against A and fresh B for each candidate. Inspect each assertion against the public contract, especially the Django SQL scope, and check for tests that fail both or pass both. If the evidence cannot distinguish the alleged defect and its correction, the claimed mechanism for review's value weakens even if official success remains six. Next, run a predeclared lower-review-budget comparison against generation at the same total resource caps; current evidence does not establish the smallest useful review allowance.

**Two-week research bet.** Week 1: freeze tasks, prompts, sources, generation settings, replay semantics, physical-retry accounting and dollar guards. Run repeated, randomized-order comparisons of high generation, ordinary continuation, fresh review/repair and history review/repair at matched caps. Track actual prices, retries, full wall time and verification failures; predeclare no grade-based fallback and keep all failures. Audit whether cheaper, narrower checks reject invalid candidates before expensive review completes. Week 2: replicate on held-out tasks and a wider objectively graded benchmark; report variation rather than choosing the best seed. Continue only if gated repair beats the strongest generation-only policy at matched resources and valid oracles survive independent replay. Otherwise, prefer generation and treat review as a diagnostic tool.

**Audit and replication.** Selected runtime prompts, tools, patches, prices and grader artifacts are included; the implementation-assistant session outside the workspace is unavailable. `report/replication.md` and the offline planner specify new host/source/configuration and stage commands, not live validation. The preserved pilot requires exactly nine eligible seeds and four-second pacing; preflight stops on a cap-excluded tenth task. SDK resolution, images and provider compatibility remain external. Read `report/operations.md`, `report/evidence.md` and `implementation/REPRODUCE.md`. The stdlib renderer verifies this three-page, 10-point PDF; Markdown is editable source.
