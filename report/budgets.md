# Retrospective shared-query-budget analysis

This is an offline reconstruction from selected existing trajectories and patch-linked grades. No new model calls, sandbox commands or official grading runs were performed. It does not predict how the model would behave if given a different budget in its prompt.

## Policy fixed before replay

Every task receives one total logical-query allowance from **20, 30, 50, 75, 100, 130, 160**. All ten tasks remain in the denominator. These are matched **query caps**, not matched dollar limits.

- **Default generation:** consume its recorded query prefix, with generation capped at 100. Credit A only if native submission completes within the allowance.
- **High generation:** the same outer query allowance, using its independent high-reasoning trace and existing 100-query generation cap.
- **Fresh high review/repair:** generate A with at most 100 queries; spend remaining allowance on at most 30 review queries; if the frozen structural gate accepts a completed candidate, spend remaining allowance on at most 30 repair queries. The allowance is shared, not reset for each stage.
- If A does not submit, mark DNF and do not review it. If review is unfinished or produces no routed candidate, keep A. If repair is unfinished, keep the original submitted A, never an ungraded intermediate edit. Charge all consumed queries, including unsuccessful partial phases and response-bearing format errors.
- A completed submitted B is selected regardless of its grade. Official grades are read only to score the already selected patch, never to choose between A and B.

Stopping earlier is an explicitly modeled wrapper policy. Its fallback decisions are derived, not historical observations of budget-aware agents. Recorded prompts, response prices and cache hits are held fixed. Verification/tool execution adds no model queries to this allowance; its time and other infrastructure costs are not thereby zero.

## Sources: exactly which runs

All are exported beneath `evidence/runs/` unless noted.

| Run | Selected baseline tasks |
| --- | --- |
| `a-001` | `django__django-11999`, `sympy__sympy-18621` |
| `b-001` | `django__django-11001`, `pytest-dev__pytest-7168` |
| `c-001` | `sympy__sympy-14396` only |
| `d-001` | `scikit-learn__scikit-learn-13142` only |
| `e-001` | `psf__requests-1963`, `scikit-learn__scikit-learn-12471` |
| `c-missing-001` | `pydata__xarray-4094` replacement attempt |
| `d-missing-001` | `astropy__astropy-12907` replacement attempt |

The failed original Xarray/Astropy attempts are not added to their replacements. SymPy-18621 and sklearn-13142 never submit within the 100-query A limit; their consumed prefix prices remain included.

High generation uses `a-baseline-high-steps100-001`, `b-baseline-high-steps100-001`, `c-baseline-high-steps100-001`, `d-baseline-high-steps100-001`, and `e-baseline-high-steps100-001`, bound through `export-baseline-high-steps100-001` to the graded patches.

The pipeline uses **only** `review-pilot-high-q30-fresh20261125-161509` and `repair-fresh-20261125-215551`, execution `execution-001`. Neither earlier reviews nor repeat repair `repair-fresh-20261125-225753` contributes queries or prices.

Grades come from `evidence/grader/eval-001`, `evidence/grader/grade-baseline-high-20261126-214154`, and `evidence/grader/repair-evaluation-20261125-215551`. Each credited grade must bind to the selected patch. Only the two changed primary B patches were newly graded; pipeline totals compose those outcomes with unchanged A grades. Minimal and history review controls are not additional budget-replay policies.

## Results: recorded response-price prefixes

Dollar values are totals across ten tasks, not per-task budgets.

| Total query cap per task | A success | A USD | High success | High USD | Review/repair success | Review/repair USD |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 20 | 0/10 | 0.28881455 | 0/10 | 0.50905489 | 0/10 | 0.28881455 |
| 30 | 1/10 | 0.44821998 | 2/10 | 0.84111976 | 1/10 | 0.45727329 |
| 50 | 4/10 | 0.64786365 | 6/10 | 1.18215647 | 4/10 | 0.80846426 |
| 75 | 4/10 | 0.79486857 | 9/10 | 1.20039221 | 5/10 | 1.11003947 |
| 100 | 5/10 | 0.88503415 | 9/10 | 1.20039221 | 6/10 | 1.28755817 |
| 130 | 5/10 | 0.88503415 | 9/10 | 1.20039221 | 6/10 | 1.28979864 |
| 160 | 5/10 | 0.88503415 | 9/10 | 1.20039221 | 6/10 | 1.28979864 |

Django's recovery requires **27 A + 28 review + 9 repair = 64 queries**. At 63, repair is incomplete and A remains selected. At 64, submitted B can be scored as resolved. Xarray requires **63 + 19 + 19 = 101** queries for submitted B. At 100, its last repair response is excluded and A remains selected; both A and B are unresolved, so the success count is unchanged. The full pipeline's extra query adds less than $0.01; the table retains the exact prefix totals.

Across this grid, positive-success frontier points are default A at 30, 50 and 100, and high generation at 50 and 75 (ties at larger caps retained). Review/repair points are dominated or tied. The zero-success point at cap 20 is nondominated only relative to the supplied positive-budget grid; a no-compute, empty-submission policy would trivially cost less for zero successes.

High generation changes from six successes at cap 50 to nine at 75 for $0.02 more recorded response price. These discrete jumps reflect **submission boundaries**, not newly measured changes in reasoning quality. Default A's 50-to-75 range spends more without an additional completed success. Plateaus beyond 100 for generation or 130 for this pipeline follow the fixed stage caps and completed traces, not a claim that arbitrary additional compute has no value.

## Outputs and cache sensitivity

- [Recorded-prefix Pareto plot](../results/budget_recorded.svg)
- [Hypothetical cache Pareto plot](../results/budget_cache.svg)
- [Completed success versus total query cap](../results/budget_success_by_queries.svg)
- [Per-task stage consumption and selection](../results/budget_per_task.csv)
- [Policy summaries and frontier flags](../results/budget_policies.csv)
- [Machine-readable method and source provenance](../results/budget_accounting.json)

The plots show sampled points with dotted connecting curves as visual guides; review/repair uses filled diamond markers. The guides add no measurements and do not estimate smooth performance between caps.

The cache view applies the existing full-final-A-prefix model only to **consumed repair responses**. A, review, completion prices and outcomes are unchanged. Under aligned-prefix assumptions, the full pipeline at cap 160 is $1.28 rather than $1.29, a modeled credit of approximately $0.01. This is sensitivity analysis, not observed cache savings or a second experiment. Missing cache counts remain missing unless their saved response prices reconcile with the token rates.

Model-response costs are charged once, not inherited again from A history; [accounting](accounting.md) defines the scope. Latency analysis is omitted because severe provider limits, pacing, retries, tool execution and environment setup confound comparisons.

## Reproduction

From the repository root, using Python 3.12 or newer:

```bash
python3 -I -B tools/analyze_budgets.py
python3 -I -B tools/analyze_budgets.py --check
```

The first command writes only six derived budget artifacts. The second reconstructs and compares bytes without writing. Evidence, grading files, source identities and original aggregate results are unchanged. A prospective comparison with budget-aware agents and matched dollar ceilings remains a separate future experiment.
