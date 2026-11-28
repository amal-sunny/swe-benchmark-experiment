# Offline operational audit

## Boundary and spend

This ledger covers **only the 18 selected exported run directories and three grading campaigns**.
It includes seven original/replacement baseline directories (all available trajectories and two tracked
original Astropy/Xarray failures), five independent high-generation shards, their derived export,
three review settings, and both repair runs. Controls and repeat repair are historical spend, not
extra successes in the chosen pipeline. The original parent failures are excluded from policy
selection but retained in the full historical ledger with **unknown**, not zero, usage and
bill-equivalent costs. Their cash charges are covered separately by the user attestation below.
No other campaign/debugging/provider activity is included or inferred. `provenance/exclusions.json`
lists omitted files within selected trees; all unselected run directories are outside the export,
not a workspace-wide inventory. No origin path was followed.

| Unique response-price cohort | Known USD |
| --- | ---: |
| primary_chosen_baseline | 1.68695807 |
| primary_high_fresh_review | 0.40320705 |
| primary_first_repair | 0.06665355 |
| independent_high | 1.20039221 |
| minimal_control | 0.21724587 |
| history_control | 0.26154762 |
| repeat_repair | 0.10539631 |

**Chosen raw pipeline known subtotal: $2.15681867.**
**All selected unique known response prices: $3.94140068**
across 1904 unique response IDs. These are recorded bill-equivalent prices,
not actual paid charges or an invoice. The independent high generation is a separate cohort;
its export is nonincremental, with zero *additional model API* cost, not a new paid run.
Grading likewise uses no model API; compute charges are not established by that fact.
There are 1 logical queries without a saved response and two
missing original attempt trajectories. The known subtotal is not a complete historical cost.
Own adapter reservation/error counters are reported only when saved; shared concurrent ledger
deltas are not used as task-only or HTTP counts. No real operational ledger is accessed.

Actual selected-run model-API cash charges are **$0 USD**,
status `user_attested`, based on the user's 2026-11-28
question-tool clarification: "no actual charges, but the billed rates are accurate".
The versioned declaration is `report/operator_attestations.json` (SHA-256
`161571a0578964ff537655721788c978dde84e1bbd80421350b2cb1c1e7d2fac`), loaded and included in the JSON audit, not immutable export evidence.
It attests zero actual cash charges for all selected experiment model-API runs (including controls,
repeat repair and missing/failed attempts), and accurate saved bill-equivalent rates. It does **not**
fill in missing tokens, responses, failed-dispatch prices, or full historical bill-equivalent costs.
Non-API export/grading rows retain null cash charges: zero additional API usage does not establish
compute billing. Unselected campaigns, other provider activity and host/grader compute are outside
this attestation's scope. The selected-run cash claim is satisfied by **user attestation**, not an
independently verified provider invoice, free-tier eligibility determination, or $100 reconciliation.
There is **no established evidence of overspend here**; no whole-account budget conclusion is drawn.

The latency-waiver answer was "Verbal or private guidance" on the same date,
status `user_attested`. This records verbal/private guidance with **no
public written proof**, not independently verified provider policy or measured latency compliance.

Canonical within-run/cross-run duplicate response IDs are fatal before output publication.
Expected embedded baseline archive prefixes are verified against the selected baseline IDs and
response metadata, listed in JSON, and excluded from charging again. The high export describes
the same response set and is not added to the unique union.

## Bounded operational intervals

| Interval kind | Known | Unknown |
| --- | ---: | ---: |
| container_dispatch_to_task_trajectory_save | 20 | 2 |
| saved_phase_elapsed_metadata | 31 | 0 |
| saved_public_replay_elapsed | 8 | 1 |
| grader_container_create_to_removed | 21 | 1 |
| grader_reported_test_runtime | 21 | 0 |
| saved_controller_check | 0 | 12 |
| derived_export | 0 | 1 |

Generation bounds use each task's image/container dispatch log line through exactly that task's
trajectory-save line, never a neighboring or interleaved task. For high Django-11999 in
`a-baseline-high-steps100-001/minisweagent.log`, lines 4–6 give
`2026-11-26 19:21:26,219` → `2026-11-26 19:30:43,041`, **556.822 seconds**.
All log coordinates are one-based; metadata coordinates are JSON pointers (array indices zero-based).
Timezones are **unspecified**, not guessed UTC. Date-less same-day durations require ordered,
unambiguous times; an end clock before the start remains unknown rather than assuming midnight.

Saved review/repair elapsed metadata are reported separately from generation logs. Replay timings,
controller checks, grader container-create-to-removed bounds, and grader-reported test runtimes
are distinct kinds. They can overlap or repeat equivalent metadata and **must not be added**.
Repair restore/cleanup attestations without elapsed fields remain unknown, not fabricated timed
verification. Grader logs are the export's timestamped status-only derivatives, with test/patch
bodies stripped. Missing bounds are retained with reasons in CSV and JSON.

These are operational bounds including local orchestration, tools, retries/waits where enclosed,
not intrinsic model speed, provider response latency, query-budget-cut runtime, or verified genuine
end-to-end pipeline elapsed time. Parallel wall times are never summed.

## Xarray A/B source equivalence, not reselection

The JSON audit verifies differing patch SHA-256 values but identical source hunks and blob IDs.
The only byte difference is the `index` line mode `100755` → `100644`; pure Git-diff metadata
normalization makes the patches identical. This establishes source equivalence, not full repository
mode equivalence or correctness. **Official B remains selected, 19 repair calls, unresolved.**
A saved public model-tool reproducer still emitted `AssertionError`; the precise safe excerpt,
trajectory message/content-line coordinate, patch identities, mode lines, and official grade source
are in `results/operational_audit.json`. No hidden/gold test body is copied.

## Offline reproduction and gaps

Use Python 3.12+ as `$PY` (available in this workspace at `../.venv-baseline/bin/python`).
Run `$PY -I -B tools/analyze_operations.py` from this repository; add `--check` for read-only
byte-for-byte verification. The command uses only stdlib and local selected export data. It does
not call a provider, Docker, grading, network, credentials, a real quota ledger, or Git.
Outputs are only `results/operational_intervals.csv`, `results/experiment_spend.csv`,
`results/operational_audit.json`, and this report; evidence/provenance/implementation and other
analyses remain immutable. The separate operator declaration is a read-only generator input.
JSON records checksums for every input read, including that declaration.

Outstanding external facts: independent invoice confirmation (distinct from the satisfied user-attested
selected-run cash claim), public written waiver proof, missing original-failure usage, failed-dispatch
bill-equivalent prices/unsaved SDK retries, and activity outside the selected export.
