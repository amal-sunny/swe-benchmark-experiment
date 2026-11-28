# Reproduction guide

There are two different operations: **recompute the report from saved evidence** and **run a new coding-agent experiment**. The first should need no provider calls or Docker. The second needs a prepared external host, paid-call authorization and frozen inputs. Documentation preparation did not run either experiment or official grading.

## Pins and prerequisites

- Dataset: `SWE-bench/SWE-bench_Lite`, revision `b0dde1093fe417d83b7184254edf8199c1f0dff5`, split **test**, the exact ten IDs/base commits in the exported `cohort.json`. Do not use Mini's default split or replace failed tasks.
- Mini SWE-agent: **2.4.6**, commit `04d809ceab9df28f9adaed044884180159172930`.
- Recorded model route: `gemini/gemini-3.5-flash-lite`; the route name is historical evidence, not a promise of current availability, pricing or identical behavior.
- Official Docker evaluation with solver/reviewer inputs isolated from full grader snapshots and hidden tests. Use the recorded harness provenance and local image IDs; do not silently substitute a current harness/image.
- Existing Python dependencies, provider environment and truthful shared quota identity for new live work. Nothing here authorizes reading credential values, resetting a ledger, pulling images or starting a model request.

The source `profile.json` is not a dependency lock for every historical SDK/provider component. A pinned Mini commit alone does not reproduce the provider, pacing, cache or model behavior. Verify those boundaries before claiming a faithful replication.

## A. Recompute existing evidence offline

Run these commands from the repository root, using Python 3.12 or newer as `python3` (standard library only). They use local evidence only: no provider, Docker, installs, network or new grading.

```bash
# Read-only export hashes and credential scan; destination defaults to this repo.
python3 -I -B tools/export_evidence.py --verify

# Read-only reconstruction and byte comparison against all six saved results.
python3 -I -B tools/verify_results.py

# Regenerate the six aggregate results (writes results/, never source evidence).
python3 -I -B tools/analyze.py

# Reconstruct the six additional retrospective budget artifacts.
python3 -I -B tools/analyze_budgets.py

# Read-only byte comparison for those budget artifacts.
python3 -I -B tools/analyze_budgets.py --check

# Read-only byte comparison for the four offline operations artifacts.
python3 -I -B tools/analyze_operations.py --check

# Regenerate those operations artifacts only (not source evidence or the attestation).
python3 -I -B tools/analyze_operations.py
```

`tools/analyze.py` writes `results/per_task.csv`, `results/policies.csv`, `results/accounting.json`, [recorded.svg](../results/recorded.svg), [normalized100.svg](../results/normalized100.svg) and [hypothetical_cache.svg](../results/hypothetical_cache.svg). `tools/analyze_budgets.py` separately writes `budget_per_task.csv`, `budget_policies.csv`, `budget_accounting.json`, `budget_recorded.svg`, `budget_cache.svg` and `budget_success_by_queries.svg` under `results/`; see [budget replay semantics](../report/budgets.md). Its fixed grid is 20, 30, 50, 75, 100, 130 and 160 total queries per task. All stages share that allowance; this is not a per-stage reset. `tools/verify_results.py` recomputes these same six artifacts in memory and compares exact bytes without writing; `python3 -I -B tools/analyze.py --check` is equivalent. Do not execute historical experiment launchers to regenerate plots.

The separate [offline operational audit](../report/operations.md) is rebuilt by `tools/analyze_operations.py`. Its four outputs are [operational_intervals.csv](../results/operational_intervals.csv), [experiment_spend.csv](../results/experiment_spend.csv), [operational_audit.json](../results/operational_audit.json) and [operations.md](../report/operations.md). The versioned [operator_attestations.json](../report/operator_attestations.json) is a read-only input, not a generated result or immutable provider evidence. Selected-run actual model-API cash charges are **$0, `user_attested`**, not independently invoice-verified; the saved known bill-equivalent response prices total **$3.94140068 across 1904 unique response IDs**. These are different quantities, and missing bill-equivalent costs remain unknown. Operational intervals have distinct, potentially overlapping bounds; do not sum them into end-to-end runtime or treat them as intrinsic model latency. See the audit for scope and gaps. Neither operations command executes experiment scripts or accesses credentials/a real quota ledger.

Export verification checks only the portable export's manifest hashes and credential scan. It does not execute frozen bundles, revalidate historical absolute paths or certify byte identity with originals after a recorded redaction.

Portable export verification passes after redaction hardening. It does not certify relocated execution of historical source-bound bundles. Result-byte verification and PDF verification are separate checks.

Inspect the reconstruction's source references and export manifests. Confirm these invariant outputs:

| Check | Expected |
| --- | --- |
| Fixed cohort size | 10 |
| Historical baseline / primary policy known USD | 1.68695807 / 2.15681867 |
| Normalized A | 0.88503415 USD; 556 queries; 5/10 |
| Eligible high fresh review | 0.33811094 USD; 155 queries; 8 tasks |
| Primary repair | 0.06665355 USD; 28 queries; two changed patches |
| Normalized primary, no extra hypothetical cache | 1.28979864 USD; 739 queries; 6/10 |
| Additional modeled cache credit / modeled total | 0.01080864 / 1.27899000 USD |
| Independent high generation | 1.20039221 USD; 396 queries; 9/10 |

Unknown price/timing values must remain unknown. The plot titles/legends must distinguish recorded response prices, retrospective normalization and hypothetical cache credit. Never alter original trajectories, source hashes, recorded prices or grading outcomes to make a derived result agree.

## A.1. Final report in LaTeX

The preferred final source is [memo.tex](../report/memo.tex), with a result table, workflow schematic and two-panel vector plot. See [LaTeX build instructions](../report/LATEX.md) for packages, provenance and the compilation boundary.

```bash
# Read-only check of canonical CSVs and generated LaTeX fragments; not a PDF check.
python3 -I -B tools/render_latex.py --check

# Regenerate the two fixed figure/table fragments using stdlib only.
python3 -I -B tools/render_latex.py

# Only with an ALREADY installed pdflatex and the documented packages:
python3 -I -B tools/render_latex.py --compile
```

No TeX compiler was available locally, so **LaTeX compilation/pagination remain unverified**. The source targets three A4 pages with 10-point body text. Compile mode invokes two bounded passes with shell escape disabled and publishes `report/memo-latex.pdf` only on success, at most three pages and no overfull boxes. It does not install/download packages or replace the previous text-only PDF. Visually inspect the resulting figures and page breaks before submission.

## A.2. Previous text-only PDF (retained)

```bash
# Standard library only; writes the PREVIOUS report/memo.pdf from memo.md.
python3 -I -B tools/render_memo.py

# Read-only deterministic bytes plus layout checks for that previous PDF only.
python3 -I -B tools/render_memo.py --check
```

The previous renderer maps the three Markdown sections to exactly three A4 pages, with 10-point Courier, 11.5-point leading and 36-point side margins. It rejects overflow and checks line widths, vertical bounds, page tree, PDF offsets and stream lengths. It is deterministic and remains available without TeX, but **does not render the new LaTeX report or its plots**.

History-review prices/calls are available, but its repair B and final policy outcome remain unobserved (—); do not replace null with inherited A or a synthetic six. A structural-gate `keep_A` is pre-repair, not the final full-history policy. Result verification, budget-prefix reconstruction and PDF rendering are not new experiments. Shared-query-cap curves are now derived; prospective budget-aware behavior and matched-dollar experiments remain unmeasured.

## B. Fresh-host experiments: use the complete scoped recipe

Follow [the fresh-host replication recipe](../report/replication.md) for the complete sequence: genuine pinned pip VCS install and dependency limitations, writable source copy, native configuration, sanitized public dataset, five explicit default and five independent high shards, prediction export, fresh full-cohort official evaluation, explicit evaluation-manifest binding, fresh review prepare → plan → execute, sparse repair prepare → plan → execute, and changed-patch grading/composition. Nothing in that recipe authorizes network, provisioning, provider calls or Docker now, and it has not been live-validated.

The stdlib-only planner prints JSON by default, writes only a new requested plan file, and has **no execution option**. For example, from this repository root (use a real relocated source path on another host):

```bash
python3 -I -B tools/plan_replication.py --workspace /srv/replication-001
# With an existing writable parent outside the source repository:
python3 -I -B tools/plan_replication.py --workspace /srv/replication-001 \
  --output /srv/replication-001-plan.json
python3 -I -B tools/plan_replication.py --workspace /srv/replication-001 \
  --check /srv/replication-001-plan.json
```

`--check` is read-only exact validation against the explicit flags/current static source identity, not execution or host-readiness certification. Default A is explicitly labeled a **bounded100 replication**, preserving the original fixed profile and deriving the native step limit separately; `--generation-mode original-uncapped` records the alternative. High generation uses ordered native `-c` overrides after the config. Optional `--high-output-tokens` is a changed-cap variant, not exact historical equivalence. Runtime SDK versions are not historically locked.

The fresh recipe has three mandatory compatibility checks:

- Generation's exported `MSWEA_GLOBAL_CONFIG_DIR` must not leak into review/repair. Their displayed commands explicitly use `env -u MSWEA_GLOBAL_CONFIG_DIR`, allowing the preserved runtime to choose each bundle's `mini-config`. Raw plan consumers must honor `unset_environment`, not only copy `argv`.
- **After review preparation, before planning/execution**, run the read-only `review-preflight` bridge in the recipe/plan. The preserved pilot requires **exactly nine eligible seeds**. Its preparation catches the tenth-seed cap exception and writes that task as ineligible with `ValueError: too many eligible seeds`; it does not fail preparation when all ten qualify. The bridge inspects the hash-bound ten-row `cohort-status.json` list, stops unless exactly nine are eligible, and stops on any cap-excluded row even if nine remain. Preserve all tasks/statuses; never omit a successful tenth. Fresh results can naturally yield an unsupported count, and then the current preserved pilot cannot execute. Adapting it requires a separately declared, authorized **versioned implementation-adaptation experiment**, not silently changing the preserved source/policy.
- The shared interval must be **exactly 4 seconds** throughout, not merely >=4. `baseline.run` takes pacing from the fixed four-second profile while high/review/repair inherit runtime pacing; differing intervals are rejected by ledger metadata. Every emitted generation/review/repair command includes a read-only supplied-interval/ledger-header guard (`quota_preflight_argv` for raw consumers). Stop if authoritative shared policy differs; do not lower it or reset, replace or split ledgers to fit.

### Original-host CLI reference only

`implementation/legacy/` is the preserved baseline/research implementation. The remaining examples in this section describe **the original provisioned host only**, not a fresh-host quickstart. In particular the pilot CLI preparation defaults to `runs/eval-001/manifest.json`; the fresh recipe instead explicitly calls the supported Python `pilot.prepare(..., manifest=...)` function with a new evaluation manifest. Historical bundles can bind absolute paths, local image IDs and source hashes. Do not edit a frozen bundle to bypass those checks. Keep original evidence read-only and prepare new bundles for new work.

Within the legacy baseline directory, these are the source entry points:

```text
python -I -B baseline.py {prepare,configure,run,export} ...
python -I -B research/study.py {phase0,pilot,cache,review-compare} ...
python -I -B research/repair.py {prepare,plan,execute} ...
python -I -B research/repair.py grading {prepare,grade,collect,report} ...
```

`baseline.py prepare --download` explicitly downloads/sanitizes the pinned cohort; this is not an offline reporting step. `baseline.py run` plans by default; `--execute` crosses the live boundary. Existing source shell launchers contain historical quota settings and launch commands: they are provenance, **not safe universal quickstarts**. The independent high baseline used a native Mini 100-step solve with an explicit high reasoning override; it is not the retrospective A cap.

### Fresh/history review preparation and planning

On the correctly provisioned host, from the legacy baseline directory, choose fresh, unused output paths under `runs/`. Preparation and planning are intended to be offline. The same exact-four-second shared-policy check and explicit Mini-config unset apply on this host. Define/use `check_interval` from section 4 of the linked recipe with the original host's interpreter and authoritative ledger; stop rather than replacing any mismatched policy. After **each** preparation, run the recipe's read-only cohort bridge with that bundle path before planning it: require exactly nine genuinely eligible rows and no `too many eligible seeds` cap exclusion. These examples are instructions, not evidence of a new execution:

```bash
FRESH=runs/review-fresh-replication-001
HISTORY=runs/review-history-replication-001

check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR python -I -B research/study.py pilot --prepare --bundle "$FRESH" \
  --review-context fresh --reasoning-effort high --max-output-tokens 16384
check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR python -I -B research/study.py pilot --prepare --bundle "$HISTORY" \
  --review-context history --reasoning-effort high --max-output-tokens 16384
# STOP: run the recipe's cohort-status bridge separately for "$FRESH" and "$HISTORY".
# Continue only if both pass exact-nine/no-cap-exclusion checks; never edit their statuses.
check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR python -I -B research/study.py pilot --plan --bundle "$FRESH" \
  --prepared-dir .runtime/prepared --execution-output "$FRESH/execution-001"
check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR python -I -B research/study.py pilot --plan --bundle "$HISTORY" \
  --prepared-dir .runtime/prepared --execution-output "$HISTORY/execution-001"
```

Stop on any source/input/image/quota mismatch. The original comparator requires matching pinned A, cohort, model/generation/source/budgets/images and shared-quota policy. Folder names do not establish matched conditions. A complete nine-seed legacy pair can exceed one 450-attempt window; never reset or relabel quota to hide this. The normalized eight-task analysis is a derivative filter, not a command to silently remove tasks from a new experiment.

### Sparse repair preparation and planning

The supported primary review archive is `runs/review-pilot-high-q30-fresh20261125-161509`, `execution-001`. For a new repair bundle on the original provisioned host:

```bash
REVIEW=runs/review-pilot-high-q30-fresh20261125-161509
REPAIR=runs/repair-fresh-replication-001

check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR python -I -B research/repair.py prepare \
  --review-bundle "$REVIEW" --review-execution "$REVIEW/execution-001" \
  --prepared-dir .runtime/prepared --bundle "$REPAIR" \
  --repair-queries 30 --reasoning-effort high --max-output-tokens 16384
check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR python -I -B research/repair.py plan \
  --bundle "$REPAIR" --execution-output "$REPAIR/execution-001"
```

The repair cap is independently declared, not unused review allowance. Expected routing from this archive is Django-11001 and Xarray-4094. Repair uses A solving history, not review history, and records new usage separately. There is no accepted `--public-checks` option: the archived public reproduction gate routes repair, but native changed submission selects B without a post-submission public-check gate. The first native submission/exit ends solving; no grade-based fallback is permitted.

**Live boundary:** `research/study.py pilot --execute` and `research/repair.py execute` start sandbox/model work when eligible. No executable live command is needed to inspect this report. Before any future invocation, independently authorize it and establish real metered-spend safeguards; the preserved query/quota tooling is not a shared dollar hard guard.

### Official grading and composition

The verified repair-grading sequence is:

1. `grading prepare --selection-manifest <final-selection.json> --output <fresh-evaluation-dir> --dataset-json <full-grader-snapshot>` freezes changed predictions outside runtime inputs. With no changed B, no full dataset is required.
2. `grading grade --bundle <evaluation-dir> --harness-python <pinned-harness-python>` prints a plan. Adding `--execute` starts official Docker grading and is a separate authorization boundary.
3. `grading collect --bundle <evaluation-dir>` collects reports.
4. `grading report --bundle <evaluation-dir> --existing-a-bundle runs/eval-001` composes provenance-matched unchanged A grades with the changed B grades.

Only changed B patches are newly graded. If grade provenance is missing, retain `reuse_pending`/unknown rather than inventing a grade or silently running the full cohort. A regressing B stays selected B; grading never acts as a solution selector.

## C. Before calling a replication complete

Freeze the same ten tasks and correctness criteria; separate solver and grader material; declare generation/review/repair caps, effort and order; log logical calls and physical retries; retain failures and unknown prices; record actual wall time including verification/pacing; and preserve every submitted patch and decision. Run a genuine matched-budget sweep on held-out or independently repeated tasks before describing a general cost–performance curve. The memo's cheapest replay falsification and two-week plan are proposals, not completed work.
