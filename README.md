# Counterexample review versus more generation

**Where should a coding agent spend its next unit of inference-time compute: solving more carefully, or reviewing and repairing its first solution?**

We study this question on a **small sample of 10 SWE-bench Lite tasks that seemed feasible based on past results**, using Mini SWE-agent 2.4.6 and `gemini/gemini-3.5-flash-lite`, without training or fine-tuning.

[Research report — LaTeX](report/memo.tex) · [Cost–performance figure](results/budget_recorded.svg) · [Success versus budget](results/budget_success_by_queries.svg) · [Per-task results](results/per_task.csv) · [Analysis choices](report/analysis_choices.md)

## The experiment

Our proposed strategy separates discovering a defect from fixing it:

```text
Generate solution A
    → review A in a fresh context
    → reproduce a concrete counterexample against A
    → repair only routed tasks, retaining A's solving history
    → grade the selected solution
```

The motivation is selective compute allocation: do not extend every solving trajectory when a reviewer might identify the few patches that need more work. Fresh review avoids inheriting the solver's entire line of reasoning; history-retaining repair avoids reconstructing the solution from scratch.

We compare:

1. **Default generation:** the initial solution A.
2. **Fresh review + targeted repair:** high-reasoning review, public counterexample replay and bounded repair.
3. **Review controls:** default/minimal fresh review and a history-conditioned reviewer.
4. **Independent high-reasoning generation:** spend compute on a stronger initial solve instead of adding a review stage.

All ten tasks remain in the success denominator. Official SWE-bench grading supplies the correctness criterion; hidden grading material is kept out of solving and review. Submitted replacements are selected before grading, not chosen by their eventual scores.

## Results

**Selective review/repair improves default generation from 5/10 to 6/10. Independent high-reasoning generation reaches 9/10 at lower recorded response price and fewer calls than the review/repair pipeline.** In this setting, strengthening generation is the better compute allocation; review's opportunity is to become cheaper and more discriminating.

| Strategy | Cohort response price, USD | Logical queries | Resolved / 10 |
| --- | ---: | ---: | ---: |
| Default A, retrospective 100-query cap | 0.88503415 | 556 | 5 |
| A + eligible fresh high review + targeted repair | 1.28979864 | 739 | 6 |
| Same pipeline, hypothetical additional repair-cache reuse | 1.27899000 | 739 | 6 |
| Independent high-reasoning generation | 1.20039221 | 396 | 9 |

Costs use the recorded usage and prices in the run data. The selected experiments, including controls and repeat repair, total **$3.94**; free API access made actual charges **$0.00**. Unaccounted requests are excluded from the analysis rather than estimated. [Analysis choices](report/analysis_choices.md) explains the scope.

The additional success is Django-11001. Repair uses **9 new calls for Django and 19 for Xarray**; Xarray remains unresolved and its B is source-equivalent to A. The 6/10 result combines official grades for changed B submissions with matching unchanged-A grades. Default/minimal review finds no candidate; history review supplies a candidate but has no completed repair outcome. History review is a reviewer with access to A's history, **not ordinary solver continuation**.

## Where to draw the compute limit

Instead of paying for another generation campaign at every candidate limit, we reuse the saved trajectories to examine **20, 30, 50, 75, 100, 130 and 160 total queries per task**. Each allowance is shared across generation, review and repair, with stage ceilings of 100/30/30. Review requires a completed A; repair additionally requires a replayed candidate. This asks which completed solutions survive a stopping policy and where selective follow-up is worth its cost.

- At **50** queries, default generation gives **4/10 for $0.65**.
- At **75**, high generation gives **9/10 for $1.20**, versus **5/10 for $1.11** for review/repair.
- With enough allowance for the full capped pipeline, review/repair gives **6/10 for $1.29**.

This is **retrospective stopping-policy analysis**, not a set of newly executed budget-aware agents or matched-dollar experiments. It avoids additional inference spend for exploring these limits; it does not undo spend already incurred. Only submitted, grade-linked solutions receive credit, and consumed partial work remains priced. [Analysis choices](report/analysis_choices.md) explains the caps, routing, infrastructure exclusions and separate cache scenario; [budget details](report/budgets.md) retains the full definitions.

## Qualitative analysis and research directions

The cost bottleneck is fault discovery: fresh high review costs **$0.34**, about five times the **$0.07** repair stage, for one additional success. The Django repair succeeds in nine calls; Xarray consumes 19 without a substantive correction. This favors making critique more targeted rather than extending every solve with a broad reviewer.

With more time and compute, we would explore:

- **Targeted critique and selective escalation:** use focused checks around the patch and public-contract edge cases, escalating only when there is a concrete concern.
- **Localized candidate portfolios:** propose several distinct fixes and use public execution feedback to choose between them, combining Agentless-style structure with CodeT-style agreement.
- **Branching repair and reflection memory:** compare alternative diagnoses, abandon contradicted paths and retain concise failure observations so later attempts do not repeat the same investigation.

The [two-week plan in the report](report/memo.tex) develops these performance–cost directions. [Related work](report/related_work.md) connects them to Self-Refine, Reflexion, CodeT, SWE-Search and Agentless. These are proposed methods, not additional completed experiments.

**Latency analysis is omitted.** Harsh provider rate limits, pacing, retries, tool execution and environment overhead make elapsed time unrepresentative of the inference approach.

## Repository guide

| Location | Purpose |
| --- | --- |
| `report/memo.tex` | Main research report: hypothesis, experiments, figures, findings and next experiment |
| `results/` | Per-task outcomes, policy comparisons and cost–performance figures |
| `implementation/legacy/` | Experiment implementation: generation, review, selective repair and official evaluation |
| `evidence/runs/`, `evidence/grader/` | Saved experiment trajectories, submitted patches, replay observations and grading outcomes |
| `report/analysis_choices.md` | Why and how trajectories/costs are normalized for the research comparison |
| `study/`, `tools/` | Supporting analysis and figure-generation code; not the research contribution |
| `provenance/` | Supporting records connecting exported evidence to its originals: inventories, hashes, redactions and omissions |

`provenance/` answers **“Where did this evidence come from, and what changed when it was packaged?”** It does not explain the algorithm or contribute another result. Its role is traceability; most readers can stay with the report and results. See [supporting evidence notes](report/evidence.md) for details.

### Supporting documentation

- [Analysis choices and cost rationale](report/analysis_choices.md); [detailed accounting](report/accounting.md).
- [Experiment reproduction](implementation/REPRODUCE.md); [fresh-host recipe](report/replication.md).
- [LaTeX/figure instructions](report/LATEX.md). The included figure fragments can be compiled with the report; PDF generation and final layout are left to the author. The previous text-only `report/memo.pdf` is not a rendering of the LaTeX source.
- [Original challenge](challenge.md); [operational timing and spend details](report/operations.md).

Original evidence and recorded outcomes are retained; presentation changes do not rewrite them. Mini's [upstream license](implementation/mini-swe-agent/LICENSE.md) is included. The benchmark root license is unavailable in this export; check upstream terms before redistribution.
