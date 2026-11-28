"""Fail-closed external runtime, bounded Docker-only execution; no downloads."""
from __future__ import annotations

import fcntl
from contextlib import contextmanager
import os
from pathlib import Path
import re
import selectors
import shutil
import shlex
import subprocess
import tempfile
import time
import uuid

from .common import (BASE, baseline, digest, json_bytes, parse_json, read_json,
                     read_regular, require, runtime_path)
from .pilot import (MODEL, POLICY, REVIEW_COMMAND, frozen_model_overrides,
                    frozen_review_context, load_bundle, model_overrides)

PATH = "/opt/miniconda3/envs/testbed/bin:/opt/miniconda3/bin:/usr/local/bin:/usr/bin:/bin"
# Cache placement only: pytest prepends ADDOPTS, so explicit user CLI -o wins.
# Never clear caches, select tests, or require a particular investigation style.
CLEAN_ENV = ["env", "-i", "PATH=" + PATH, "HOME=/tmp", "LC_ALL=C", "TMPDIR=/tmp",
             "XDG_CACHE_HOME=/tmp/pilot-cache", "PYTEST_ADDOPTS=-o cache_dir=/tmp/pilot-pytest-cache",
             "PYTHONDONTWRITEBYTECODE=1", "GIT_CONFIG_NOSYSTEM=1",
             "GIT_CONFIG_COUNT=1", "GIT_CONFIG_KEY_0=safe.directory",
             "GIT_CONFIG_VALUE_0=/testbed"]
BOUNDS = {"command_seconds": 180, "command_grace_seconds": 2, "host_grace_seconds": 5,
          "max_commands": 80, "command_bytes": 4096, "submission_bytes": 131072,
          "sandbox_seconds": None, "output_bytes": 32768,
          "compute_policy": "baseline-equivalent: no pilot CPU, memory, PID, nofile, fsize or thread caps; "
                            "inherited image/daemon/host limits still apply",
          "lifetime_policy": "no aggregate active or wall-time cap; context cleanup; interrupted host may leave orphan",
          "core_dumps": "disabled"}


def host(argv, *, data=None, seconds=30) -> dict:
    """Only caller-constructed Docker argv. Never model-generated host commands.

    Retain only a bounded output prefix, draining/discarding overflow until exit.
    Overflow never kills the Docker client or leaves its exec running. On host
    timeout only the client is killed here; exec callers must contain the command
    by confirming container removal before returning control.
    """
    require(isinstance(argv, list) and argv[0] == "docker", "host dispatch must be fixed Docker argv")
    start = time.monotonic()
    captured = bytearray()
    truncated, error = False, None
    limit = BOUNDS["output_bytes"]
    with tempfile.TemporaryFile() as stdin:
        if data:
            stdin.write(data)
        stdin.seek(0)
        proc = subprocess.Popen(argv, stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            with selectors.DefaultSelector() as selector:
                os.set_blocking(proc.stdout.fileno(), False)
                selector.register(proc.stdout, selectors.EVENT_READ)
                while selector.get_map() or proc.poll() is None:
                    remaining = seconds - (time.monotonic() - start)
                    if remaining <= 0:
                        error = "host_timeout"
                        proc.kill()
                        break
                    # One bounded read per iteration also checks deadlines under
                    # continuous output; never buffer or spool discarded bytes.
                    for key, _ in selector.select(min(0.05, remaining)):
                        try:
                            chunk = os.read(key.fd, 65536)
                        except BlockingIOError:
                            continue
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        available = limit - len(captured)
                        captured.extend(chunk[:available])
                        truncated = truncated or len(chunk) > available
                    if not selector.get_map() and proc.poll() is None:
                        time.sleep(min(0.02, max(0, remaining)))
            proc.wait(timeout=5)
        finally:
            try:
                if proc.poll() is None:
                    try:
                        proc.kill()
                    finally:
                        proc.wait(timeout=5)
            finally:
                proc.stdout.close()
    # Replacement characters can expand invalid input. Reserve note space only
    # after decoding so the warning stays visible and UTF-8 stays within the cap.
    encoded = bytes(captured).decode("utf-8", "replace").encode("utf-8")
    truncated = truncated or len(encoded) > limit
    note = b"\n[output truncated; command status reported separately]\n" if truncated else b""
    text = encoded[:max(0, limit - len(note))].decode("utf-8", "ignore") + note[:limit].decode("ascii")
    reason = (error or ("command_execution_unconfirmed" if proc.returncode < 0 else
                       "output_limit_exceeded" if truncated else
                       "complete" if proc.returncode == 0 else "container_command_error"))
    return {"returncode": proc.returncode, "output": text, "exception_info": error,
            "output_truncated": truncated, "reason_code": reason,
            "command_completed": error is None and proc.returncode >= 0,
            "elapsed_seconds": time.monotonic() - start}


def local_image(tag: str) -> str:
    result = host(["docker", "image", "inspect", tag, "--format", "{{.Id}}"])
    image = result["output"].strip()
    require(result["returncode"] == 0 and re.fullmatch(r"sha256:[0-9a-f]{64}", image),
            "missing local image; pulling is forbidden")
    return image


def quota_gate():
    """Validate explicit shared quota without Mini imports or environment mutation."""
    from .pilot_review import trusted_import
    quota = trusted_import("quota", BASE / "quota.py")
    names = ("MINI_QUOTA_LEDGER", "MINI_QUOTA_SCOPE", "MINI_QUOTA_WINDOW",
             "MINI_REQUEST_ALLOWANCE", "MINI_MIN_INTERVAL_SECONDS")
    require(all(os.environ.get(key) for key in names), "explicit shared quota variables required: " + ", ".join(names))
    path = Path(os.environ["MINI_QUOTA_LEDGER"])
    require(path.is_absolute(), "shared quota ledger must be absolute under BASE runs/.runtime")
    runtime_path(path)  # forbid escape, symlinks, and paths outside runs/ or .runtime/
    gate = quota.RequestGate.from_env()
    require(gate.allowance > 0, "shared quota allowance must be positive and <=450")
    gate.pilot_snapshot_reservations = 0
    if path.exists():
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(descriptor, "r") as stream:
            fcntl.flock(stream.fileno(), fcntl.LOCK_SH)
            gate._validate_file(stream)
            state = gate._replay(stream.read())  # no create/reset; compatible concurrent snapshot
            gate.pilot_snapshot_reservations = state.count
    return gate


def usage_priced_cost(accounting, pricing):
    """Native calculated response pricing, never a reconciled invoice or hard guard."""
    return {"actual_usage_priced_cost_usd": accounting["cost_usd"] if accounting["cost_known"] else None,
            "pricing": None, "pricing_source": "native_mini_litellm_response_pricing",
            "billing_cost_usd": None,
            "billing_note": "calculated response pricing, not a reconciled invoice; unknown response costs "
                            "and failed dispatch billing remain unknown; no cross-process $100 hard guard"}


def preflight(args, *, live=False) -> dict:
    """Plan does not probe Docker/provider or import Mini. Execute probes only local prerequisites."""
    blockers, images = [], {}
    bundle, tasks = None, {}
    report = {"mode": "execute_preflight" if live else "offline_plan", "blockers": blockers,
              "model": args.model, "new_model_calls": 0, "full_pair_driver_ready": False,
              "bounds": BOUNDS, "images": images, "cache_scope": POLICY["cache_scope"], "pricing": None}
    try:
        bundle = runtime_path(args.bundle)
        manifest, rows = load_bundle(bundle)
        report["review_context"] = frozen_review_context(bundle, manifest)
        frozen_review_context(bundle, manifest, getattr(args, "review_context", None))
        overrides = frozen_model_overrides(bundle, manifest)
        report["frozen_model_overrides"] = overrides
        requested = model_overrides(getattr(args, "reasoning_effort", None),
                                    getattr(args, "max_output_tokens", None))
        require(all(key in overrides and overrides[key] == value for key, value in requested.items()),
                "model override conflicts with frozen bundle; prepare a fresh bundle to change settings")
        from .pilot_review import effective_model_config
        generation = report["effective_generation_settings"] = {}
        for row in rows:
            if row["eligible"]:
                iid = row["instance_id"]
                config = read_json(bundle / "seeds" / iid / "native-config.json")
                kwargs = effective_model_config(config, overrides)["model_kwargs"]
                generation[iid] = {"max_tokens": kwargs["max_tokens"],
                                   "reasoning_effort": kwargs.get("reasoning_effort"),
                                   "reasoning_effort_present": "reasoning_effort" in kwargs,
                                   "reasoning_parameter": "model_kwargs.reasoning_effort",
                                   "output_parameter": "model_kwargs.max_tokens"}
        require(manifest["eligible_count"] == 9 and sum(r["eligible"] for r in rows) == 9,
                "exact nine eligible seeds required")
        prepared, destination = runtime_path(args.prepared_dir), runtime_path(args.execution_output)
        require(not destination.exists(), "execution output must be fresh")
        require(destination.is_relative_to(bundle) and destination != bundle, "execution output must be inside bundle")
        require(not prepared.is_relative_to(bundle) and not bundle.is_relative_to(prepared), "prepared/bundle overlap")
        require(not destination.is_relative_to(prepared) and not prepared.is_relative_to(destination), "output/prepared overlap")
        cohort = read_json(bundle / "cohort.json")
        baseline.validate_prepared(prepared, cohort)
        report["prepared_manifest_sha256"] = digest(read_regular(prepared / "manifest.json"))
        from .history import validate_initial_task
        tasks = {}
        for shard in baseline.SHARDS:
            for line in read_regular(prepared / shard / "test.jsonl").splitlines():
                task = parse_json(line)
                tasks[task["instance_id"]] = task
        for row in rows:
            if row["eligible"]:
                iid = row["instance_id"]
                validate_initial_task(read_json(bundle / "seeds" / iid / "original.traj.json"), tasks[iid])
        report["prepared_verified"] = True
    except (ValueError, OSError, KeyError, TypeError) as error:
        blockers.append("bundle/prepared: " + str(error))
        rows = []
    try:
        gate = quota_gate()
        from .pilot_review import retry_settings
        retries = retry_settings()
        report["retry_settings"] = retries
        report["shared_quota"] = {"ledger": str(gate.path), **gate._metadata(),
                                  "pilot_logical_limit": POLICY["max_logical_queries"],
                                  "max_attempts_per_query": int(retries["MINI_MAX_ATTEMPTS"]),
                                  "remaining_last_known": max(0, gate.allowance - gate.pilot_snapshot_reservations),
                                  "reservations_last_known": gate.pilot_snapshot_reservations,
                                  "snapshot_note": "preflight snapshot only; concurrent callers may consume allowance; not a reservation",
                                  "dispatch_limit": "remaining shared allowance; every retry reserved"}
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as error:
        blockers.append("shared quota: " + str(error))
    if args.model != MODEL:
        blockers.append("model substitution forbidden; historical Gemini must match")
    if not any(os.environ.get(key) for key in ("GEMINI_API_KEY", "GOOGLE_API_KEY")):
        blockers.append("Gemini credentials absent; no credential discovery or dotenv allowed")
    if not live:
        blockers.append("Docker/image/dependency/clean-HEAD checks require explicit --execute on external machine")
        return report
    if blockers:
        return report  # Invalid frozen intent/prerequisites must never reach Docker or Mini.
    return live_preflight(bundle, tasks, rows, report)


def live_preflight(bundle, tasks, rows, report):
    from .pilot_investigation import PublicImportBlocked, sandbox_audit
    blockers, images = report["blockers"], report["images"]
    if not shutil.which("docker"):
        blockers.append("Docker executable absent")
    else:
        try:
            info = host(["docker", "info", "--format", "{{.ServerVersion}}"])
            require(info["returncode"] == 0 and not info["exception_info"]
                    and not info.get("output_truncated"), "Docker daemon unavailable")
            for row in rows:
                if row["eligible"]:
                    iid = row["instance_id"]
                    config = read_json(bundle / "seeds" / iid / "native-config.json")
                    tag = config["environment"]["image"]
                    expected = ("docker.io/swebench/sweb.eval.x86_64." + iid.replace("__", "_1776_") + ":latest").lower()
                    require(tag == expected, "image/task mismatch")
                    images[iid] = local_image(tag)
        except (ValueError, OSError) as error:
            blockers.append("Docker: " + str(error))
    if not blockers:
        try:
            from .pilot_review import runtime_imports
            runtime_imports(bundle)  # local dependencies/identity only, no dispatch
            # Verify every A setup before ANY model query. Disposable, no review history.
            for row in rows:
                if row["eligible"]:
                    iid = row["instance_id"]
                    box = Sandbox(images[iid], tasks[iid]["base_commit"], read_regular(bundle / "seeds" / iid / "A.patch"))
                    report.setdefault("setup_checks", {})[iid] = box.checks
                    try:
                        with box:
                            pass
                    except PublicImportBlocked as error:
                        if type(error) is not PublicImportBlocked:
                            raise
                        audit = sandbox_audit(box, "preflight")
                        require(audit["isolation_verified"] and not audit["unsafe_isolation"]
                                and audit["containment_verified"] and audit["cleanup_verified"],
                                "public import block safety audit failed")
                        report.setdefault("task_environment_blocks", {})[iid] = {
                            "failure_code": PublicImportBlocked.failure_code,
                            "failure_stage": PublicImportBlocked.failure_stage,
                            "failure_scope": "task", "campaign_stop_required": False,
                            "status": "environment_blocked", "new_model_calls": 0,
                            "audit": audit}
        except (ValueError, RuntimeError, ImportError, OSError) as error:
            blockers.append("runtime/setup: " + type(error).__name__ + ": " + str(error)[:3000])
    return report


class Sandbox:
    """A new container per review/replay. No volumes, Docker socket or host/secret env."""

    def __init__(self, image, base, patch):
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image), "image must be local content ID")
        require(re.fullmatch(r"[0-9a-f]{40}", base), "unsafe pinned base")
        self.image, self.base, self.patch = image, base, patch
        self.name = "review-pilot-" + uuid.uuid4().hex
        self.commands, self.empty_negative, self.checks = 0, 0, []
        self.health_fault = False
        self.health_reason_code = None
        self._contained = False
        self._removed = False
        self._wait_started = None
        self.submission_only = False
        self.invalid_submission_attempts = 0

    def _end_model_wait(self):
        self._wait_started = None

    @contextmanager
    def model_wait(self):
        """Native-loop compatibility context; neither waits nor actions have an aggregate cap."""
        require(self._wait_started is None, "nested model wait unsupported")
        self._wait_started = time.monotonic()
        try:
            yield
        finally:
            self._end_model_wait()

    def fixed(self, argv, data=None):
        try:
            result = host(["docker", "exec", "-i", self.name, *argv], data=data,
                          seconds=BOUNDS["command_seconds"] + BOUNDS["host_grace_seconds"])
        except BaseException as error:
            self.checks.append({"kind": "setup", "argv": argv, "error_type": type(error).__name__})
            raise
        self.checks.append({"kind": "setup", "argv": argv, **result})
        require(result["returncode"] == 0 and not result["exception_info"] and not result.get("output_truncated"),
                f"sandbox setup error: command={argv!r} rc={result['returncode']} "
                f"exception={result['exception_info']!r} reason={result['reason_code']} "
                f"output={result['output'][:1500]}")
        return result["output"]

    def __enter__(self):
        try:
            result = host(["docker", "run", "--detach", "--pull=never", "--name", self.name,
                           "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                           "--ulimit", "core=0:0",
                           "--log-driver", "none", "--entrypoint", "/bin/sleep", self.image, "infinity"])
            self.checks.append({"kind": "container_start", **result})
            require(result["returncode"] == 0 and not result["exception_info"] and not result.get("output_truncated"),
                    f"cannot start bounded sandbox: image={self.image} rc={result['returncode']} "
                    f"exception={result['exception_info']!r} reason={result['reason_code']} "
                f"output={result['output'][:1500]}")
            inspected = host(["docker", "inspect", self.name, "--format", "{{json .Mounts}}"])
            self.checks.append({"kind": "container_mount_check", **inspected})
            require(inspected["returncode"] == 0 and not inspected["exception_info"]
                    and not inspected.get("output_truncated")
                    and parse_json(inspected["output"]) == [],
                    "image-declared mounts are forbidden")
            self.setup()
            return self
        except BaseException as error:
            self.__exit__(type(error), error, error.__traceback__)
            raise

    def setup(self):
        env = list(CLEAN_ENV)
        git = env + ["git", "-C", "/testbed", "-c", "core.hooksPath=/dev/null"]
        image_head = self.fixed(git + ["rev-parse", "HEAD"]).strip()
        status = ["status", "--porcelain", "--untracked-files=all"]
        require(not self.fixed(git + status).strip(), "image repository not clean")
        if image_head != self.base:
            self.fixed(git + ["checkout", "--detach", self.base])
        restored_head = self.fixed(git + ["rev-parse", "HEAD"]).strip()
        require(restored_head == self.base, "restored HEAD differs from validated prepared base")
        require(not self.fixed(git + status).strip(), "restored repository not clean")
        self.checks.append({"kind": "base_restoration", "image_head": image_head,
                            "expected_base": self.base, "restored_head": restored_head})
        self.fixed(["/bin/sh", "-c", "cat > /tmp/pilot-A.patch"], self.patch)
        sha = self.fixed(["sha256sum", "/tmp/pilot-A.patch"]).split()[0]
        require(sha == digest(self.patch), "A transport checksum mismatch")
        git = git + ["apply"]
        self.fixed(git + ["--check", "/tmp/pilot-A.patch"])
        self.fixed(git + ["/tmp/pilot-A.patch"])
        # Drop write permissions before any untrusted execution; uid 65534 cannot
        # change root-owned A/script, even if the reproduction tries to fix source.
        self.fixed(["/bin/sh", "-c", "chmod -R a-w /testbed && chmod 444 /tmp/pilot-A.patch"])
        ownership = ("import os; assert all(os.lstat(os.path.join(p,n)).st_uid != 65534 "
                     "for p,ds,fs in os.walk('/testbed') for n in ds+fs)")
        self.fixed(env + ["python", "-I", "-c", ownership])
        self.applied_diff = self.fixed(env + ["git", "-C", "/testbed", "diff", "--binary", "HEAD"])
        # Exercise exactly the review/replay UID, cwd, environment and timeout.
        # The root-owned source remains frozen; Git trusts only this fixed path.
        health = self.execute({"command": "git status --porcelain --untracked-files=all"})
        self.checks.append({"kind": "unprivileged_git_preflight", **health})
        require(health["returncode"] == 0 and not health["exception_info"] and not health.get("output_truncated"),
                "unprivileged Git preflight failed")
        from .pilot_investigation import check_public_imports
        check_public_imports(self, shlex.quote)

    def _submit(self, command):
        """Intercept exact sentinel plus raw JSON object (or legacy quoted JSON).

        Prevalidate before native exit so malformed requests can be corrected.
        Ordinary stdout is never inspected; no submission is shell-executed.
        """
        if not isinstance(command, str):
            return
        explicit = re.match(r"^\s*" + re.escape(REVIEW_COMMAND) + r"(?=$|\s)", command)
        if not explicit:
            return
        payload = {"invalid_submission": "invalid submit syntax or JSON"}
        raw_json = json_bytes(payload).decode("utf-8")
        if len(command.encode("utf-8")) <= BOUNDS["submission_bytes"] and "\x00" not in command:
            remainder = command[explicit.end():].lstrip()
            try:
                # Canonical raw JSON must never pass through shell tokenization.
                if remainder.startswith(("{", "[")):
                    source = remainder
                else:
                    parts = shlex.split(remainder)
                    source = parts[0] if len(parts) == 1 else ""
                parsed = parse_json(source)
                if isinstance(parsed, dict):
                    raw_json, payload = source, parsed
            except (ValueError, TypeError, RecursionError):
                pass
        from .pilot_review import parse_candidate
        from .pilot_policy import denial_result
        try:
            parse_candidate({"exit_status": "Submitted", "review_submission": payload})
        except (ValueError, TypeError, KeyError, SyntaxError, RecursionError, OverflowError) as error:
            self.invalid_submission_attempts += 1
            result = denial_result("invalid_submission")
            validation_error = str(error)[:500]
            result["extra"].update(invalid_submission_attempt=self.invalid_submission_attempts,
                                   validation_error=validation_error)
            result["output"] += " Validation error: " + validation_error
            self.checks.append({"kind": "submission_denial", **result})
            return result
        from minisweagent.exceptions import Submitted
        raise Submitted({"role": "exit", "content": raw_json,
                         "extra": {"exit_status": "Submitted", "submission": raw_json,
                                   "review_submission": payload}})

    def execute(self, action, cwd=""):
        command = action.get("command")
        submitted = self._submit(command)
        if submitted is not None:
            return submitted
        self._end_model_wait()
        from .pilot_policy import denial_result
        if self.submission_only:
            result = denial_result("submission_only_phase")
            self.checks.append({"kind": "policy_denial", **result})
            return result
        require(not self.health_fault and self.commands < BOUNDS["max_commands"] and self.empty_negative < 3,
                "command/health circuit breaker open")
        require(isinstance(command, str) and 0 < len(command.encode("utf-8")) <= BOUNDS["command_bytes"]
                and "\x00" not in command, "invalid/oversized container command")
        require(cwd in ("", "/testbed", "/tmp/pilot-replay"), "unsupported controller working directory")
        self.commands += 1
        started = time.monotonic()
        try:
            result = host(["docker", "exec", "--user", "65534:65534", "--workdir", cwd or "/testbed", self.name,
                           *CLEAN_ENV, "timeout", "-k", str(BOUNDS["command_grace_seconds"]),
                           str(BOUNDS["command_seconds"]), "bash", "--noprofile", "--norc", "-c", command],
                          seconds=BOUNDS["command_seconds"] + BOUNDS["command_grace_seconds"]
                                  + BOUNDS["host_grace_seconds"])
        except BaseException:
            self.health_fault = True
            self.health_reason_code = "command_collection_error"
            result = {"returncode": None, "output": "command output collection failed",
                      "exception_info": "command_collection_error", "output_truncated": False,
                      "reason_code": self.health_reason_code, "health_reason_code": self.health_reason_code,
                      "command_completed": False, "elapsed_seconds": time.monotonic() - started}
            try:
                self._contain()
            finally:
                result.update(containment_source="container_removed" if self._contained else "cleanup_failed",
                              cleanup_succeeded=self._contained)
                self.checks.append({"kind": "untrusted_command", "command": command, **result})
            raise
        self.empty_negative = self.empty_negative + 1 if result["returncode"] < 0 and not result["output"].strip() else 0
        if result.get("exception_info") == "host_timeout":
            reason = "host_timeout"
        elif result["returncode"] < 0:
            reason = "command_execution_unconfirmed"
        elif result["returncode"] in (124, 137):
            reason = "command_timeout"
        elif result.get("exception_info") or not result.get("command_completed", True):
            reason = "command_execution_unconfirmed"
        else:
            reason = "output_limit_exceeded" if result.get("output_truncated") else result["reason_code"]
        self.health_fault = reason in ("host_timeout", "command_timeout", "command_execution_unconfirmed")
        self.health_reason_code = reason if self.health_fault or reason == "output_limit_exceeded" else None
        result.update(reason_code=reason, health_reason_code=self.health_reason_code,
                      command_completed=not self.health_fault)
        result["extra"] = {"elapsed_seconds": result["elapsed_seconds"], "command_index": self.commands,
                           "health_consecutive_empty_negative": self.empty_negative,
                           "validation_accepted": False}  # rc=0 or zero tests are NEVER validation.
        if self.health_fault:
            # Neither a dead Docker client nor an inner timeout confirms that
            # descendants are gone. Removal must finish before control returns.
            try:
                self._contain()
            finally:
                result.update(containment_source="container_removed" if self._contained else "cleanup_failed",
                              cleanup_succeeded=self._contained)
                self.checks.append({"kind": "untrusted_command", "command": command, **result})
        else:
            result["containment_source"] = "command_completed"
            self.checks.append({"kind": "untrusted_command", "command": command, **result})
        return result

    def get_template_vars(self):
        return {"cwd": "/testbed", "timeout": BOUNDS["command_seconds"]}

    def serialize(self):
        return {"info": {"pilot_sandbox": {"image_id": self.image, "bounds": BOUNDS, "checks": self.checks}}}

    def citation(self, candidate):
        citation = candidate.get("citation", {})
        if not isinstance(citation, dict):
            citation = {}
        path, lines = citation.get("path"), citation.get("lines")
        result = {"path": path, "lines": lines, "evidence_found": False,
                  "semantic_assessment": "model_assessed"}

        def rejected(code):
            return dict(result, reason_code=code)

        if not isinstance(path, str) or not path or "\x00" in path:
            return rejected("citation_path_invalid")
        public = Path(path)
        if (public.is_absolute() or ".." in public.parts or not public.parts
                or any(re.search(r"(^test|test[s_]?\.|gold|grader|dataset|\.git)", p, re.I)
                       for p in public.parts)):
            return rejected("citation_path_invalid")
        if not isinstance(lines, str) or not re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*", lines):
            return rejected("citation_line_range_invalid")
        try:
            first, last = map(int, lines.split("-"))
        except ValueError:
            return rejected("citation_line_range_invalid")
        if not 1 <= first <= last <= first + 100:
            return rejected("citation_line_range_invalid")
        evidence = citation.get("evidence")
        if not isinstance(evidence, str) or not 0 < len(evidence) <= 2000 or "\x00" in evidence:
            return rejected("citation_evidence_mismatch")
        # Fixed Python 3.5-compatible checker: citation rejection is data, while
        # failure to execute this checker remains an infrastructure exception.
        program = """import json, os, pathlib, re, sys
code = 'citation_path_invalid'
try:
    root = pathlib.Path('/testbed')
    p = pathlib.Path(os.path.realpath(str(root / sys.argv[1])))
    if root in p.parents and not any(re.search(r'(^test|test[s_]?\\.|gold|grader|dataset|\\.git)', part, re.I) for part in p.relative_to(root).parts):
        if not p.exists():
            code = 'citation_path_missing'
        elif p.is_file():
            try:
                text = p.read_text(encoding='utf-8').splitlines()
            except (UnicodeError, OSError):
                code = 'citation_path_invalid'
            else:
                first, last = int(sys.argv[2]), int(sys.argv[3])
                if last > len(text):
                    code = 'citation_line_range_invalid'
                elif sys.argv[4] not in '\\n'.join(text[first-1:last]):
                    code = 'citation_evidence_mismatch'
                else:
                    code = 'citation_matched'
except (OSError, ValueError, RuntimeError):
    pass
print(json.dumps({'reason_code': code, 'evidence_found': code == 'citation_matched'}))
"""
        text = self.fixed([*CLEAN_ENV, "python", "-I", "-c", program,
                           path, str(first), str(last), evidence])
        checked = parse_json(text)
        codes = {"citation_path_invalid", "citation_path_missing", "citation_line_range_invalid",
                 "citation_evidence_mismatch", "citation_matched"}
        require(isinstance(checked, dict) and checked.get("reason_code") in codes
                and type(checked.get("evidence_found")) is bool
                and checked["evidence_found"] == (checked["reason_code"] == "citation_matched"),
                "citation checker protocol failure")
        return dict(result, **checked)

    def replay(self, script: str):
        self.fixed(["/bin/sh", "-c", "cat > /tmp/pilot-repro.py && chmod 444 /tmp/pilot-repro.py"], script.encode())
        before = self.fixed(["sha256sum", "/tmp/pilot-repro.py"]).split()[0]
        self.fixed(["/bin/sh", "-c", "mkdir /tmp/pilot-replay && chmod 555 /tmp/pilot-replay"])
        # Both script location and working directory are outside the repository.
        result = self.execute({"command": "PYTHONPATH=/testbed python -B /tmp/pilot-repro.py"},
                              cwd="/tmp/pilot-replay")
        # Timeout containment has already destroyed this sandbox; preserve its
        # result rather than masking it with a checksum exec on a dead container.
        after = None if self._removed else self.fixed(["sha256sum", "/tmp/pilot-repro.py"]).split()[0]
        result.update(script_sha256=before,
                      script_unchanged=None if after is None else before == after == digest(script.encode()),
                      setup_errors=False, restore_id=self.name, image_id=self.image)
        return result

    def _contain(self):
        """Synchronously remove the container, recording confirmed removal once."""
        if self._contained:
            return
        try:
            result = host(["docker", "rm", "--force", self.name], seconds=10)
        except BaseException as error:
            self.checks.append({"kind": "cleanup", "cleanup_succeeded": False,
                                "error_type": type(error).__name__})
            raise RuntimeError("sandbox containment failed") from error
        succeeded = (result["returncode"] == 0 and not result["exception_info"]
                     and not result.get("output_truncated"))
        self.checks.append({"kind": "cleanup", "cleanup_succeeded": bool(succeeded), **result})
        if not succeeded:
            raise RuntimeError("sandbox containment failed")
        self._contained = self._removed = True

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            self._contain()
        except RuntimeError:
            if exc_type is None:
                raise
        return False


def execute(args, preflight_report):
    """All prerequisites were checked across all nine seeds before dispatch."""
    from .pilot_review import review_one
    require(not preflight_report["blockers"], "blocked preflight")
    bundle, output = runtime_path(args.bundle), runtime_path(args.execution_output)
    output.mkdir(parents=True, exist_ok=False)
    baseline.write_new(output / "preflight.json", json_bytes(preflight_report))
    _, rows = load_bundle(bundle)
    eligible = [row for row in rows if row["eligible"]]
    task_limit, campaign_limit = POLICY["max_queries_per_seed"], POLICY["max_logical_queries"]
    require(type(task_limit) is int and task_limit > 0
            and 0 < POLICY["finalization_queries"] <= task_limit
            and len(eligible) == POLICY["max_eligible_seeds"]
            and task_limit * len(eligible) == campaign_limit,
            "campaign logical budget invariant failed")
    cohort = read_json(bundle / "cohort.json")
    bases = {r["instance_id"]: r["base_commit"] for r in cohort["instances"]}
    results, logical_used = [], 0
    termination = "completed_all_eligible"
    for row in eligible:
        if logical_used + task_limit > campaign_limit:
            termination = "campaign_logical_budget"
            break
        result = review_one(bundle, row["instance_id"], bases[row["instance_id"]],
                            preflight_report["images"][row["instance_id"]], output, preflight_report["pricing"])
        results.append(result)
        used = result["accounting"].get("logical_model_queries")
        if type(used) is not int or not 0 <= used <= task_limit:
            logical_used = None
            termination = "accounting_error"
            break  # Unknown usage must stop dispatch, not prevent report persistence.
        logical_used += used
        require(logical_used <= campaign_limit, "campaign logical budget exceeded")
        if result.get("campaign_stop_required", bool(result.get("runtime_error"))):
            termination = result.get("runtime_error") or "runtime_error"
            break
    amounts = [r["accounting"]["actual_usage_priced_cost_usd"] for r in results]
    own_dispatch = {}
    for key in ("reservations", "responses", "errors"):
        values = [(r["accounting"].get("pilot_dispatch_counters") or {}).get(key) for r in results]
        own_dispatch[key] = (sum(values) if all(type(v) is int and v >= 0 for v in values) else None)
    if any(r.get("accounting_error") or r["accounting"].get("accounting_error") for r in results):
        termination = "accounting_error" if termination == "completed_all_eligible" else termination
    shared = dict(preflight_report.get("shared_quota", {}))
    # Only the last observed shared ledger count is meaningful under concurrency.
    if results:
        last = (results[-1]["accounting"].get("physical_gate_counters") or {}).get("after")
        if isinstance(last, dict) and type(last.get("reservations")) is int:
            shared["reservations_last_known"] = last["reservations"]
            allowance = shared.get("allowance")
            if type(allowance) is int:
                shared["remaining_last_known"] = max(0, allowance - last["reservations"])
        else:
            shared["reservations_last_known"] = None
            shared["remaining_last_known"] = None
    shared["snapshot_note"] = ("last known snapshot only; concurrent callers may consume allowance; "
                               "not a reservation and not pilot-only dispatch telemetry")
    budget = {"logical_query_limit": campaign_limit, "logical_queries_used": logical_used,
              "logical_queries_remaining": (max(0, campaign_limit - logical_used)
                                            if logical_used is not None else None),
              "task_query_limit": task_limit, "tasks_planned": len(eligible),
              "tasks_processed": len(results), "tasks_remaining": len(eligible) - len(results),
              "termination_reason": termination, "shared_quota": shared,
              "pilot_dispatch_counters": own_dispatch}
    from .pilot_policy import terminal_counts
    budget["finalization_slots_per_task"] = POLICY["finalization_queries"]
    for key in ("inspection_phase_queries", "submission_only_phase_queries"):
        values = [r.get("task_budget_summary", {}).get(key) for r in results]
        budget[key] = sum(values) if all(type(v) is int for v in values) else None
    report = {"mode": "review_only", "results": results,
              "terminal_counts": terminal_counts(results),
              "probe_note": "Unsubmitted probe output is not assessed and is not a semantic oracle", "full_pair_driver_ready": False,
              "campaign_budget": budget, "termination_reason": termination,
              "actual_usage_priced_cost_usd": sum(amounts) if all(x is not None for x in amounts) else None,
              "phase2": False, "cache_scope": POLICY["cache_scope"], "actual_cost_usd": None,
              "failed_dispatch_billing": "unknown; invoice reconciliation required"}
    baseline.write_new(output / "results.json", json_bytes(report))
    return report
