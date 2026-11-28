# Operational summary

## Cost and scope

Recorded run prices are the cost ground truth for this study, and the saved billing rates are accurate.
The selected-run total is **$3.94** across
**1,904 unique response IDs**. The chosen baseline–review–repair pipeline
accounts for **$2.16**.
Actual model-API charges for all selected runs were **$0.00**.
Both the recorded-price total and actual charges are far below the **$100.00** guideline.

The analysis covers 18 selected exported run directories and three grading campaigns, including
baseline generation, independent high-generation runs, three review settings, and both repair runs.
Controls and repeat repair remain in the cost total, not in the chosen pipeline's success count.
Unaccounted requests and usage are excluded from the reported cost analysis.

| Recorded response-price cohort | USD |
| --- | ---: |
| primary_chosen_baseline | 1.68695807 |
| primary_high_fresh_review | 0.40320705 |
| primary_first_repair | 0.06665355 |
| independent_high | 1.20039221 |
| minimal_control | 0.21724587 |
| history_control | 0.26154762 |
| repeat_repair | 0.10539631 |

Recorded charges are retained in full, with each response counted once. Verified embedded baseline
prefixes and the derived high-generation export do not add duplicate charges. Grading uses no model API.

## Latency

Latency analysis is omitted. Harsh rate limits, provider pacing, retries, and the tool environment make
elapsed times unrepresentative of algorithm performance. Retained operational intervals are time
records only, documented in the technical reference below.

## Technical reference

### Accounting and provenance

The [machine audit](../results/operational_audit.json) retains the run ledger, historical generation
attempts, canonical response IDs, source hashes, and per-run accounting fields. The read-only historical
input [`report/operator_attestations.json`](operator_attestations.json), including its original status fields and source
hash, is preserved in that audit. [`provenance/exclusions.json`](../provenance/exclusions.json) lists
file exclusions within the selected export; unselected campaigns and host/grader compute are outside
the model-API analysis.

Duplicate response IDs within or across runs stop publication. Embedded baseline prefixes are verified
against baseline response IDs and metadata before exclusion from repeat charging. Own adapter counters
are used where saved; shared concurrent ledger deltas are not treated as task-only or HTTP counts.

### Operational time records

| Interval kind | With elapsed duration | Without elapsed duration |
| --- | ---: | ---: |
| container_dispatch_to_task_trajectory_save | 20 | 2 |
| saved_phase_elapsed_metadata | 31 | 0 |
| saved_public_replay_elapsed | 8 | 1 |
| grader_container_create_to_removed | 21 | 1 |
| grader_reported_test_runtime | 21 | 0 |
| saved_controller_check | 0 | 12 |
| derived_export | 0 | 1 |

These records are retained for traceability, not latency analysis. Generation bounds join each task's
container-dispatch line to its own trajectory-save line. For high Django-11999,
`evidence/runs/a-baseline-high-steps100-001/minisweagent.log`, lines 4–6 record
`2026-11-26 19:21:26,219` → `2026-11-26 19:30:43,041`, an interval of **556.822 seconds**.
Log coordinates are one-based; JSON-pointer array indices are zero-based. Timezones remain unspecified.
Date-less bounds require ordered, unambiguous clocks; no midnight crossing is assumed.

Review/repair elapsed metadata, replay records, controller checks, grader container bounds, and test
runtimes remain separate record kinds. They can overlap and are not additive; parallel wall times are
never summed. Elapsed fields, source coordinates, and record-status reasons are retained in
[`operational_intervals.csv`](../results/operational_intervals.csv) and the machine audit.

### Xarray source equivalence

Xarray's A/B patches have identical source hunks and blob IDs but differing patch hashes. Their only
byte difference is the `index` line mode `100755` → `100644`; normalizing that metadata makes the
patches identical. This establishes source equivalence, not full repository-mode equivalence or
correctness. **Official B remains selected, 19 repair calls, unresolved.** A saved public model-tool
reproducer emitted `AssertionError` for `assert unstacked.identical(D)`. The machine audit retains
the message/content-line coordinates, patch identities, mode lines, and official grade source.

### Offline reproduction

Use Python 3.12+ as `$PY` (available in this workspace at `../.venv-baseline/bin/python`).
Run `$PY -I -B tools/analyze_operations.py` from this repository; add `--check` for read-only,
byte-for-byte verification. The command uses only stdlib and local selected export data, with no
provider, network, Docker, grading, credentials, live quota ledger, or Git access.
Outputs are `results/operational_intervals.csv`, `results/experiment_spend.csv`,
`results/operational_audit.json`, and this report. Evidence, provenance, implementation, historical
inputs, and other analyses remain read-only. The machine audit records checksums for every input read.
