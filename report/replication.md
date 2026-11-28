# Fresh-host replication recipe (not a live validation)

This is a **prospective, separately authorized external-host recipe**, not a claim that a fresh run has completed or will reproduce historical scores. The offline planner only prints/writes JSON; it has **no `--execute` option**, imports no legacy/Mini modules, reads no environment/credential values, and calls no shell, subprocess, provider, Docker or installer. Commands embedded in its output are instructions, not actions performed by the planner.

The preserved source, evidence and vendored Mini remain read-only. Do not transplant old frozen bundles, rewrite absolute source paths/hashes, manufacture previous grades, or edit `profile.json` to pass checks. A fresh copy of the trusted source is made under a **new writable workspace**, with its own `legacy/runs/` and `legacy/.runtime/`. That copy, not `implementation/legacy/`, receives new artifacts.

## 1. Offline planning and source binding

Use an already available Python 3.12 interpreter for this recipe. `SRC` is the relocated repository, `W` a normalized absolute POSIX path outside it, and `PLAN` a new JSON filename outside it whose parent already exists. No original author's home-directory paths are required. The following planner calls are offline; they do not create `W`.

```bash
SRC=/srv/swebench-counterexample-study
W=/srv/replication-001
PLAN=/srv/replication-001-plan.json
python3.12 -I -B "$SRC/tools/plan_replication.py" --source-root "$SRC" \
  --workspace "$W" --output "$PLAN"
python3.12 -I -B "$SRC/tools/plan_replication.py" --source-root "$SRC" \
  --workspace "$W" --check "$PLAN"
```

Omit `--output` to print JSON only. Existing outputs are refused. `--check` is read-only: it compares the complete deterministic plan against **the supplied flags and current source bytes**, including the copied legacy sources and inspected native CLI/metadata. It does not import those sources, inspect a real ledger, validate old evidence, probe readiness, or certify an installed dependency/model/image. A changed flag/source fails the check; no binding is rewritten. A source change requires a new plan and new workspace, not patching frozen runtime bundles.

The default is `--generation-mode bounded100`: A uses native solving with a 100-step ceiling instead of the original profile's `step_limit: 0`. Use `--generation-mode original-uncapped` on **both** build/check if intentionally retaining uncapped A. The fixed source profile remains unchanged in either case; bounded A uses the existing `baseline.py run --step-limit 100` derivation. Independent high generation always uses the recorded native 100-step shape. A high-generation `--high-output-tokens N` is optional (1..65536), translates to native `model.model_kwargs.max_tokens=N`, and labels the plan a **changed output-cap experiment**. It is not a historical parameter recovered from a dependency lock. Review and repair below separately freeze high/16384, with independent 30-query stage caps.

To inspect any full, shell-quoted command without executing it, define this display-only helper. It reads only the new plan, not credentials or historical bundles.

```bash
show() {
  python3.12 -I -B -c 'import json,sys; p=json.load(open(sys.argv[1])); ids=set(sys.argv[2:]); print("\n".join(s["shell"] for s in p["steps"] if s["id"] in ids))' "$PLAN" "$@"
}
show workspace
```

The `workspace` command displayed by `show` is a complete Python entry point: it verifies source hashes, exclusively creates `W`, and copies **only code plus `cohort.json`/`profile.json`**, excluding old runs, runtime inputs, frozen audits, caches and grades. After separate authorization on the external host, copy/paste that displayed command. Do not run the entire plan through `eval`, a shell pipe, or an unattended loop. Its remaining IDs cover every stage in the sequence below, including five explicit disjoint shard commands per baseline.

## 2. Provisioning boundary: real VCS installs and local Docker images

**Stop here without explicit external-host provisioning authorization.** Network access, Git (for pip's VCS backend), package/model downloads, an available Python 3.12, Docker daemon access, sufficient disk, and preparation of the ten pinned task images are external prerequisites. None was installed, pulled, started or tested in this change. The generated plan does not pull/build Docker images. The image tags are constructed by the native runner; record the actual local immutable image IDs and stop if unavailable or mismatched. Review/repair require local images and do not authorize pulls. Provider model-route availability and compatibility also remain external facts; there is no local model download implicit in the offline plan.

After the `workspace` step only, these are the installation commands (also available as `show venv install-mini verify-mini harness-venv install-harness`). Use real `pip` VCS requirements, **not** `pip install ./implementation/mini-swe-agent`, a tarball, an editable directory, or a fabricated `direct_url.json`.

```bash
python3.12 -I -B -m venv "$W/.venv"
P="$W/.venv/bin/python"
"$P" -I -B -m pip install \
  'mini-swe-agent @ git+https://github.com/SWE-agent/mini-swe-agent.git@04d809ceab9df28f9adaed044884180159172930'
"$P" -I -B -c 'import importlib.metadata as m,json; d=m.distribution("mini-swe-agent"); u=json.loads(d.read_text("direct_url.json") or "{}"); assert d.version=="2.4.6" and u.get("vcs_info",{}).get("commit_id")=="04d809ceab9df28f9adaed044884180159172930"; print(json.dumps({"version":d.version,"direct_url":u},sort_keys=True))'
python3.12 -I -B -m venv "$W/.harness"
H="$W/.harness/bin/python"
"$H" -I -B -m pip install \
  'swebench @ git+https://github.com/SWE-bench/SWE-bench.git@02e7a74ffd0b707aab73d203fe87bdc7c76afc8e'
```

The genuine pip-generated PEP 610 `vcs_info.commit_id` is required by `baseline.native_template()`. A local source-directory install normally has directory metadata, not the required VCS commit. **Do not weaken that check or write metadata yourself.** The grader likewise verifies the official harness's installed VCS commit before executing it. Separate environments avoid silently conflating solver and grader dependencies.

The pinned Mini `pyproject.toml` declares Python `>=3.10` and these runtime dependencies (the recipe chooses **3.12**, also needed by the preserved runtime's modern APIs):

- `pyyaml`, `requests`, `jinja2`, `tenacity`, `rich`, `python-dotenv`, `typer`, `platformdirs`, `textual`, `prompt_toolkit`, `datasets`;
- `pydantic >= 2.0`;
- `litellm >= 1.75.5, != 1.82.7, != 1.82.8` (retain the compromised-version exclusions);
- `openai != 1.100.0, != 1.100.1`.

The build backend is `setuptools`. Installing the pinned VCS package resolves these declared dependencies; no `[full]`/development/cloud extras are required for this Docker path. These ranges **are not an exact SDK lock**. Historical LiteLLM/provider SDK versions, original host state, cache/pacing state and current model behavior remain unresolved. `configure` records the actually installed dependency inventory in `complete.dependencies.json`; retain it and interpreter/harness provenance for this fresh run. Request the missing historical inventory only if bit-for-bit historical environment reconstruction is required. Do not invent compatible-looking historical pins or claim live validation.

## 3. Configure natively and sanitize the public solver dataset

From this point `B` is the copied legacy root, never the preserved original. Keep the trusted adapter importable by the **console script**; Python `-I` ignores `PYTHONPATH`, so do not replace the native console invocation below with an isolated `-m` invocation and expect that variable to work. Native `get_model_class` splits a fully qualified dotted path and imports its module; the correct class is `free_tier_model.FreeTierModel`, **not** `FreeTierModel` alone. An unknown-class error can wrap a missing dependency/import, so retain sanitized diagnostics and verify the genuine environment rather than changing adapter identity.

```bash
B="$W/legacy"
export PATH="$W/.venv/bin:$PATH"
export PYTHONPATH="$B"
export PYTHONDONTWRITEBYTECODE=1 PYTHON_DOTENV_DISABLED=1
export MSWEA_GLOBAL_CONFIG_DIR="$B/.runtime/mini-config" MSWEA_SILENT_STARTUP=1
export MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT=1 MINI_MAX_ATTEMPTS=90 MINI_RETRY_WAIT_SECONDS=10
export HF_HOME="$B/.runtime/cache/huggingface"
export HF_HUB_CACHE="$HF_HOME/hub" HF_DATASETS_CACHE="$HF_HOME/datasets"
export HF_TOKEN_PATH="$B/.runtime/unused-token" HF_HUB_DISABLE_IMPLICIT_TOKEN=1 HF_HUB_DISABLE_TELEMETRY=1
export XDG_CACHE_HOME="$B/.runtime/cache"
"$P" -I -B "$B/baseline.py" configure --output "$B/.runtime/config/complete.yaml"
# Separate download consent: downloads the exact pinned public dataset.
"$P" -I -B "$B/baseline.py" prepare --download --prepared-dir "$B/.runtime/prepared"
```

`configure` merges the preserved profile into the installed native benchmark template, retaining prompts, observation templates, native tool kwargs and `BASH_ENV`; it records config/template/dependency provenance. `prepare` selects the exact ten cohort IDs/base commits from the Lite **test** split at dataset commit `b0dde1093fe417d83b7184254edf8199c1f0dff5`. It writes five two-task shard directories, each with **only** `test.jsonl`, and allowlists `instance_id`, `repo`, `base_commit`, `version`, `problem_statement`. Full grader fields must never enter those directories, native prompts, reviewer contexts or container mounts. Public repository source/tests inside the task image are available; hidden grader snapshots are not.

## 4. Runtime quota/credential boundary (public quota identity only)

Do **not** read, print, copy or check credential values as part of this recipe. A separately authorized operator supplies provider access out of band in the execution environment. The tool does not request it. No `.env` is read for this setup; never place one in the Mini config directory or task inputs.

Before any live command, the operator must supply the **real shared** `MINI_QUOTA_SCOPE`, `MINI_QUOTA_WINDOW`, `MINI_REQUEST_ALLOWANCE` and `MINI_MIN_INTERVAL_SECONDS` in the runtime environment. Scope/window are nonsecret lower-case slugs (1..64 characters). Allowance must be a positive integer at most 450; interval must be **exactly 4 seconds throughout this recipe**, matching the fixed profile. `baseline.run` overwrites the inherited interval from that profile, whereas native high/review/repair inherit the supplied interval (their adapter permits >=4); a larger supplied value therefore creates a ledger-policy mismatch, not a compatible slower run. **Stop if the authoritative shared policy/ledger requires anything other than 4 seconds**; do not lower that policy, reset, replace or split ledgers to fit this recipe. The planner statically rejects a non-four-second source profile, and every emitted generation/review/repair command first checks the supplied interval and any existing ledger header read-only. The allowance is the same fixed effective allowance for **all stages and other users of this ledger**, accounting for requests consumed outside it; never subtract it twice, increase it mid-window, split identities by shard, or relabel windows to gain calls. The preserved tooling is not a cross-process dollar hard guard: arrange real metered-spend safeguards separately. Retain unknown prices/retry billing as unknown.

```bash
# These expansions concern public quota labels, never a credential.
: "${MINI_QUOTA_SCOPE:?operator must supply genuine shared scope}"
: "${MINI_QUOTA_WINDOW:?operator must supply actual provider reset window}"
: "${MINI_REQUEST_ALLOWANCE:?operator must supply fixed effective allowance 1..450}"
: "${MINI_MIN_INTERVAL_SECONDS:?operator must supply interval exactly 4 seconds}"
export MINI_QUOTA_SCOPE MINI_QUOTA_WINDOW MINI_REQUEST_ALLOWANCE MINI_MIN_INTERVAL_SECONDS
export MINI_QUOTA_LEDGER="$B/.runtime/quota/$MINI_QUOTA_SCOPE/$MINI_QUOTA_WINDOW.jsonl"
# Read-only; no ledger creation/reservation/reset. Repeat before each stage command.
check_interval() {
  "$P" -I -B - "$MINI_MIN_INTERVAL_SECONDS" "$MINI_QUOTA_LEDGER" <<'PY'
import json,pathlib,sys
def require(ok, message):
    if not ok: raise SystemExit(message)
try: interval=float(sys.argv[1])
except ValueError: raise SystemExit('interval must be exactly 4 seconds')
require(interval == 4, 'interval must be exactly 4 seconds; stop, do not override authoritative policy')
ledger=pathlib.Path(sys.argv[2])
if ledger.exists():
    with ledger.open() as stream: header=json.loads(stream.readline())
    require(isinstance(header,dict) and header.get('event') == 'metadata'
            and type(header.get('min_interval_seconds')) in (int,float)
            and header['min_interval_seconds'] == 4,
            'authoritative ledger interval differs from 4 seconds; stop, never reset/replace/split ledgers')
PY
}
check_interval || exit 1
```

This exact ledger location is required to agree with `baseline.run`'s constructed ledger; native high generation, review and repair inherit the same location/identity/allowance. It must be the **authoritative ledger**, not an empty replacement. On a genuinely new provider window with no prior shared reservations there, the adapter can initialize it on the first real reservation. If the same scope/window already has an authoritative ledger elsewhere, **stop**: do not create a second one, copy a stale snapshot, symlink around path checks, truncate/reset, or fabricate reservations. Establish exclusive, auditable continuity with the operator before proceeding (or wait for a genuinely new provider window). A fresh workspace alone does not grant a fresh quota. Pause when the real quota is exhausted; only an actual provider reset justifies advancing the window for subsequent work. Record each actual window and preserve earlier ledgers.

## 5. Generation: default A and independent high, five explicit shards each

These are **live model + Docker boundaries** and are not authorized by documentation/planning. Inspect each plan, ensure every output is unused, and authorize individual runs. Native Mini can otherwise resume existing output directories. Do not pre-create run directories or reuse output names. There are no grader-dependent replacements or best-of attempts.

Default A below is the default **bounded100 replication**, not exactly the original uncapped A campaign. Each call first plans and then executes with a separate public plan filename. For `original-uncapped`, remove **only** `--step-limit 100` here and build/check the plan with that explicit mode.

```bash
default_shard() {
  check_interval || return
  "$P" -I -B "$B/baseline.py" run --shard "$1" \
    --quota-scope "$MINI_QUOTA_SCOPE" --quota-window "$MINI_QUOTA_WINDOW" \
    --allowance "$MINI_REQUEST_ALLOWANCE" --prepared-dir "$B/.runtime/prepared" \
    --config "$B/.runtime/config/complete.yaml" --step-limit 100 \
    --output "$B/runs/$1-default" --plan-file "$B/runs/plans/$1-default-plan.json" || return
  # Inspect the preceding plan and authorize before the next command.
  check_interval || return
  "$P" -I -B "$B/baseline.py" run --shard "$1" \
    --quota-scope "$MINI_QUOTA_SCOPE" --quota-window "$MINI_QUOTA_WINDOW" \
    --allowance "$MINI_REQUEST_ALLOWANCE" --prepared-dir "$B/.runtime/prepared" \
    --config "$B/.runtime/config/complete.yaml" --step-limit 100 \
    --output "$B/runs/$1-default" --plan-file "$B/runs/plans/$1-default-execute.json" --execute
}
# Run individually, with authorization and quota checks between calls.
default_shard a
default_shard b
default_shard c
default_shard d
default_shard e
```

For strict stage-by-stage approval, prefer `show default-a-plan`, then `show default-a` (and likewise b..e), copying only the individually approved command; the helper function is not an approval gate. Stop on any plan failure. `baseline.run` launches `mini-extra` via `PATH` and sets the adapter `PYTHONPATH` itself.

The independent high arm is a **new solve**, not continuation/review of A and not A's retrospective 100-query prefix. The native CLI merges repeated `-c` specs **left to right**; put the high override **after** the complete config. The profile remains unchanged.

```bash
high_shard() {
  check_interval || return
  test ! -e "$B/runs/$1-high" && test ! -L "$B/runs/$1-high" || return 1
  mini-extra swebench --subset "$B/.runtime/prepared/$1" --split test --workers 1 \
    --environment-class docker --model-class free_tier_model.FreeTierModel \
    -c "$B/.runtime/config/complete.yaml" -c agent.step_limit=100 \
    -c model.model_kwargs.reasoning_effort=high -o "$B/runs/$1-high"
}
high_shard a
high_shard b
high_shard c
high_shard d
high_shard e
```

If a separately declared high output-cap variant was chosen, insert `-c model.model_kwargs.max_tokens=N` after the reasoning override, exactly as shown by `show high-a`..`show high-e`. Native/provider support of reasoning effort and token caps is not guaranteed by CLI acceptance. Retain physical retries, failed dispatches, logical calls, native submissions/exits and timing. A non-`Submitted` run is DNF, not a review seed. Do not invent a Submitted result, refill a failure from another attempt, or create a fake grade to complete the table.

## 6. Predictions and fresh official baseline evaluation

After each generation group completes, export the **five explicit, selected native prediction maps**, once each. `baseline.export` fills absent predictions as empty for the fixed ten-task denominator; it does not turn missing generation into a successful submission.

```bash
"$P" -I -B "$B/baseline.py" export --preds \
  "$B/runs/a-default/preds.json" "$B/runs/b-default/preds.json" "$B/runs/c-default/preds.json" \
  "$B/runs/d-default/preds.json" "$B/runs/e-default/preds.json" \
  --output "$B/runs/export-default/predictions.jsonl"
"$P" -I -B "$B/baseline.py" export --preds \
  "$B/runs/a-high/preds.json" "$B/runs/b-high/preds.json" "$B/runs/c-high/preds.json" \
  "$B/runs/d-high/preds.json" "$B/runs/e-high/preds.json" \
  --output "$B/runs/export-high/predictions.jsonl"
```

`evaluate.prepare` does **not** accept `--preds`/a baseline plan filename. Its verified bridge is the existing group layout `a-GROUP` through `e-GROUP` under `--runs-dir`. These are exactly the names generated above. It records each selected attempt's native trajectory/prediction source and hashes, with no oracle selection. A genuinely absent native map is an incomplete generation artifact; stop and record it rather than creating a fake map just to satisfy the export command.

The next preparation commands separately authorize downloading **full grader data** into the new evaluation bundles. They are outside `.runtime/prepared`, never solver/reviewer inputs. The fresh `eval-default/manifest.json` is needed for review even before grades exist; it binds native source hashes, selected attempts, and full grading dataset hashes.

```bash
"$P" -I -B "$B/evaluate.py" prepare --run-group default --runs-dir "$B/runs" \
  --output "$B/runs/eval-default" --download-dataset
"$P" -I -B "$B/evaluate.py" prepare --run-group high --runs-dir "$B/runs" \
  --output "$B/runs/eval-high" --download-dataset
# Plans only; use the pinned official harness Python.
"$P" -I -B "$B/evaluate.py" grade --bundle "$B/runs/eval-default" --harness-python "$H"
"$P" -I -B "$B/evaluate.py" grade --bundle "$B/runs/eval-high" --harness-python "$H"
# Separate official Docker-grading approval is required for each.
"$P" -I -B "$B/evaluate.py" grade --bundle "$B/runs/eval-default" --harness-python "$H" --execute
"$P" -I -B "$B/evaluate.py" collect --bundle "$B/runs/eval-default"
"$P" -I -B "$B/evaluate.py" grade --bundle "$B/runs/eval-high" --harness-python "$H" --execute
"$P" -I -B "$B/evaluate.py" collect --bundle "$B/runs/eval-high"
```

Both groups are officially evaluated over the full fixed cohort. Grading is never a selector. Do not use full grader data, test lists, grades or failures to decide reviewer eligibility, repair routing or final patch choice. Only the grader gets `dataset.jsonl`; the pilot preparation implementation reads selected native source artifacts, **not** the gold dataset or grade reports.

## 7. Fresh review: prepare → plan → execute

The pilot CLI's `--prepare` has no manifest argument and otherwise defaults to the historical `runs/eval-001/manifest.json`. Do not copy an archive into that name. Call the verified public Python function with the new manifest explicitly. This isolated entry point uses the preserved `study.package()` loader, not a global import-path workaround, and does not alter source bindings.

Generation used `$B/.runtime/mini-config`, but review/repair require **each bundle's own `mini-config` directory**. Omitting that assignment is not enough when section 3 exported it: explicitly remove the inherited value with `env -u MSWEA_GLOBAL_CONFIG_DIR` for review/repair preparation, planning and execution. Let the preserved runtime set the correct bundle-local directory; do not assign a guessed path. The plan records this as `unset_environment` and emits safe `env -u` shell arguments. Its `shell` also includes the interval guard; consumers of raw `argv` must honor both `unset_environment` and `quota_preflight_argv` themselves.

```bash
R="$B/runs/review-fresh"
check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR "$P" -I -B -c 'import importlib,importlib.util,json,pathlib,sys
entry=pathlib.Path(sys.argv[1])/"research/study.py"
spec=importlib.util.spec_from_file_location("_fresh_study_entry",entry)
module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
pilot=importlib.import_module(module.package()+".pilot")
print(json.dumps(pilot.prepare(output=sys.argv[2],manifest=sys.argv[3],review_context="fresh",reasoning_effort="high",max_output_tokens=16384),sort_keys=True))' \
  "$B" "$R" "$B/runs/eval-default/manifest.json" || exit 1
# Mandatory read-only bridge after prepare and BEFORE native plan/execute.
# Stop on any nonzero exit; do not continue to the following commands.
env -u MSWEA_GLOBAL_CONFIG_DIR "$P" -I -B - "$R" <<'PY' || exit 1
import hashlib,json,pathlib,sys
def require(ok, message):
    if not ok: raise SystemExit(message)
bundle=pathlib.Path(sys.argv[1])
raw=(bundle/'cohort-status.json').read_bytes(); rows=json.loads(raw)
manifest=json.loads((bundle/'manifest.json').read_bytes())
require(manifest['artifacts']['cohort-status.json'] == {'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}, 'cohort status binding mismatch')
require(isinstance(rows,list) and len(rows) == 10, 'expected all ten cohort status rows')
require(all(isinstance(r,dict) and isinstance(r.get('instance_id'),str)
            and r['instance_id'] and type(r.get('eligible')) is bool
            and (r.get('reason') is None if r['eligible'] else isinstance(r.get('reason'),str) and bool(r['reason']))
            for r in rows), 'invalid cohort status schema')
require(len({r['instance_id'] for r in rows}) == 10, 'duplicate cohort status task')
require(not any('too many eligible seeds' in (r['reason'] or '').casefold() for r in rows),
        'max-seed/cap exclusion detected; stop, do not omit a successful tenth task')
eligible=sum(r['eligible'] for r in rows)
require(eligible == 9 and type(manifest.get('eligible_count')) is int
        and manifest['eligible_count'] == eligible and manifest.get('cohort_count') == 10,
        'exactly nine eligible seeds required; preserved pilot cannot execute this fresh cohort')
print('review cohort preflight passed: exactly nine eligible; no cap exclusions')
PY
# This check is also the plan's `show review-preflight` command.
check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR "$P" -I -B "$B/research/study.py" pilot --plan --bundle "$R" \
  --prepared-dir "$B/.runtime/prepared" --execution-output "$R/execution-001"
# Stop on blockers, then obtain live model/Docker approval.
check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR "$P" -I -B "$B/research/study.py" pilot --execute --bundle "$R" \
  --prepared-dir "$B/.runtime/prepared" --execution-output "$R/execution-001"
```

Eligibility requires ordinary native `Submitted` A, a nonempty consistent patch, matching model identity and hash-bound native sources. DNF/no-Submitted/empty A does **not** enter review. Retain ineligible rows in the fixed denominator. Fresh means task + frozen A patch, not the solving history. The preserved runtime requires **exactly nine eligible seeds**, not merely at most nine. Fresh results can naturally yield fewer, in which case this pilot cannot execute them.

There is also a preparation trap: `pilot.prepare` catches its tenth-seed cap exception and still writes a bundle; it does **not** reject all-ten-success preparation. `cohort-status.json` is a **list of ten task rows**, with Boolean `eligible`, nullable `reason`, `instance_id`, `selected_attempt` and `runtime_verified`. If all ten qualify, the tenth is silently marked ineligible with `reason: "ValueError: too many eligible seeds"`, while the manifest says nine eligible. The mandatory bridge checks the hash-bound status list, requires exactly nine eligible and rejects **any** row containing that cap-exclusion reason, even when the count is nine. A successful preparation/count of nine alone is insufficient.

On either unsupported outcome, stop and preserve the complete cohort/statuses. Do not edit frozen source, statuses or hashes, drop a successful tenth task, invent a DNF, or change the cohort to fit. Supporting naturally non-nine or all-ten-qualifying fresh results would require an explicitly declared, separately authorized **versioned implementation-adaptation experiment**, not execution under this preserved pilot or a claim of equivalent replication.

Review has 30 logical queries/eligible task including three finalization slots, native single-step continuation, and independent public reproduction replays before repair eligibility. A candidate claim is not confirmation. No successful review/repair count from the archive is promised for new generation. Preflight is local planning, not Docker/provider readiness validation; execute probes local prerequisites and starts live work only when preflight permits it.

## 8. Sparse repair and changed-patch grading

```bash
S="$B/runs/repair-fresh"
check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR "$P" -I -B "$B/research/repair.py" prepare --review-bundle "$R" \
  --review-execution "$R/execution-001" --prepared-dir "$B/.runtime/prepared" \
  --bundle "$S" --repair-queries 30 --reasoning-effort high --max-output-tokens 16384
check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR "$P" -I -B "$B/research/repair.py" plan --bundle "$S" --execution-output "$S/execution-001"
# Separate live repair authorization; stop on blockers.
check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR "$P" -I -B "$B/research/repair.py" execute --bundle "$S" --execution-output "$S/execution-001"
E="$B/runs/eval-changed"
"$P" -I -B "$B/research/repair.py" grading prepare \
  --selection-manifest "$S/execution-001/final-selection.json" --output "$E" \
  --dataset-json "$B/runs/eval-default/dataset.jsonl"
"$P" -I -B "$B/research/repair.py" grading grade --bundle "$E" --harness-python "$H"
# Separate changed-patch official Docker-grading authorization.
"$P" -I -B "$B/research/repair.py" grading grade --bundle "$E" --harness-python "$H" --execute
"$P" -I -B "$B/research/repair.py" grading collect --bundle "$E"
"$P" -I -B "$B/research/repair.py" grading report --bundle "$E" \
  --existing-a-bundle "$B/runs/eval-default"
```

Repair has an independent 30-query allowance, not leftover review queries. It restores **A's solving history**, not the review history, in a new base+A sandbox; native first submission/exit ends solving. An eligible changed native B remains B even if it regresses. There is no `--public-checks` post-submission selection flag and no grade-based fallback. The frozen final-selection manifest records unchanged A, changed B, DNF and routing outcomes; do not generate that file manually.

Only changed B predictions are newly graded. With no changed B, preparation needs no full dataset and grading/collection retain the empty-change semantics; do not fabricate an official grading execution or grade. The report reuses unchanged A **only from provenance-matched fresh `eval-default`**, not historical `eval-001`, high-generation results or a copied performance summary. Missing/unverified A grade provenance remains `reuse_pending`/unknown. Keep full source/hash/installed-pin/report bindings intact.

## Validation and remaining external facts

The new tests are stdlib-only and synthetic: deterministic plan/check, no execution entry point, no subprocess/network calls by the planner, static parser/CLI AST contracts, real VCS requirement shape, ordered native high overrides, five disjoint shard commands, source binding, shell-argument quoting including staged inherited-variable unsets, fixed-profile preservation, manifest bridge, exact-nine/no-cap-exclusion review preflight, four-second profile/supplied-interval/ledger-header mismatch guards, exports and grade composition. Planner-authored read-only bridges are exercised only against synthetic status/ledger fixtures; no preserved evidence script is executed. Run only this trusted workspace test suite, without legacy discovery:

```bash
python3.12 -I -B -m unittest discover -s "$SRC/tests" -p 'test_replication_plan.py'
```

This validates construction, **not** fresh-host success. Actual dependency resolution, historical SDK versions, model availability/reasoning semantics/prices, provider authorization and real shared quota continuity, installed harness VCS metadata, Docker/image availability and immutable identity, live submissions, review eligibility/routing, official grades, spend and elapsed time remain external/unobserved. Preserve those unknowns and label bounded/output-cap variants before comparing against the archived experiment.
