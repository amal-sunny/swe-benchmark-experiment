"""Native Mini review integration and deliberately untrusted structural gate."""
from __future__ import annotations

import ast
from copy import deepcopy
from dataclasses import dataclass, field
import importlib.util
import math
import os
from pathlib import Path
import re
import sys
import time

from .common import (BASE, baseline, digest, json_bytes, parse_json, read_json,
                     read_regular, require, runtime_path)
from .pilot import (MARKER, MINI, MODEL, POLICY, effective_model_config,
                    frozen_model_overrides, load_bundle)

_LOADED = None

def trusted_import(name, path):
    require(name not in sys.modules or Path(sys.modules[name].__file__).resolve() == path.resolve(),
            "untrusted module already imported")
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]

def retry_settings(environ=None):
    """Baseline-matching adapter defaults; validate without imports or dispatch."""
    env = os.environ if environ is None else environ
    quota = trusted_import("quota", BASE / "quota.py")
    attempts = env.get("MINI_MAX_ATTEMPTS", "90")
    wait = env.get("MINI_RETRY_WAIT_SECONDS", "10")
    quota.parse_count(attempts, "MINI_MAX_ATTEMPTS", minimum=1, maximum=90)
    quota.parse_seconds(wait, "MINI_RETRY_WAIT_SECONDS")
    require(env.get("MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT", "1") == "1",
            "nested Mini retries are forbidden")
    return {"MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT": "1",
            "MINI_MAX_ATTEMPTS": attempts, "MINI_RETRY_WAIT_SECONDS": wait}

def sanitized_error_label(error):
    """Return only a fixed class label, never exception text or arbitrary class names."""
    allowed = {"RateLimitError", "ServiceUnavailableError", "InternalServerError",
               "APIConnectionError", "Timeout", "AuthenticationError", "PermissionDeniedError",
               "UnsupportedParamsError", "ContextWindowExceededError", "BadRequestError",
               "NotFoundError", "QuotaExceeded", "QuotaConfigError", "QuotaError",
               "LedgerCorruptionError", "LedgerMismatchError", "ClockError",
               "ValueError", "RuntimeError", "OSError", "PublicImportBlocked"}
    kind = error if isinstance(error, str) else type(error).__name__
    return kind if kind in allowed else "OtherError"

def _quota_clock_events(model):
    """Export only fixed quota labels and finite numbers, never arbitrary telemetry text.

    Valid rows survive malformed neighbors, but counts are unknown if any row is
    invalid. This is also usable before the accounting snapshot/checkpoint.
    """
    source = getattr(model, "_pilot_clock_events", []) if model is not None else []
    if not isinstance(source, list):
        return [], False
    events, complete = [], True
    for row in source:
        if not isinstance(row, dict):
            complete = False
            continue
        event, operation, reason = (row.get(key) for key in ("event", "operation", "reason_code"))
        if (not isinstance(event, str) or event not in {"clock_recovered", "clock_error"}
                or not isinstance(operation, str) or operation not in {"reservation", "pacing", "outcome"}
                or not isinstance(reason, str) or reason not in {
                    "clock_caught_up", "clock_recovery_timeout", "invalid_wall_clock",
                    "invalid_monotonic_clock", "invalid_monotonic_progress"}
                or (event == "clock_recovered") != (reason == "clock_caught_up")):
            complete = False
            continue
        safe = {"event": event, "operation": operation, "reason_code": reason}
        valid = True
        for key in ("wall_delta_seconds", "monotonic_wait_seconds", "recovery_timeout_seconds"):
            value = row.get(key)
            try:
                finite = type(value) in (int, float) and math.isfinite(value)
            except OverflowError:
                finite = False
            if key not in row or (not finite and not (key == "wall_delta_seconds" and value is None)):
                valid = False
            if finite and key != "wall_delta_seconds" and value < 0:
                valid = False
            safe[key] = value if finite else None
        for key in ("query_index", "attempt_number", "reservation"):
            if key == "reservation" and key not in row:
                continue
            value = row.get(key)
            if type(value) is not int or value < 1:
                valid = False
            else:
                safe[key] = value
        if valid:
            events.append(safe)
        else:
            complete = False
    return events, complete

def record_sanitized_exception(agent, error):
    """Keep native exit accounting without persisting provider text or tracebacks."""
    kind = sanitized_error_label(error)
    return agent.add_messages({"role": "exit", "content": kind,
                               "extra": {"exit_status": kind, "submission": "",
                                         "exception_redacted": True}})

def runtime_imports(bundle):
    """Import exact inspected Mini 2.4.6 and baseline quota wrapper, with NO dotenv."""
    global _LOADED
    if _LOADED:
        return _LOADED
    require("minisweagent" not in sys.modules, "Mini must not have been imported before no-dotenv guard")
    # No model alternatives, endpoint overrides, registries, or proxy substitution.
    require(not any(os.environ.get(k) for k in ("OPENAI_BASE_URL", "LITELLM_MODEL_REGISTRY_PATH",
                                                "GEMINI_API_BASE", "GOOGLE_API_BASE")), "endpoint override unsupported")
    from .pilot_runtime import quota_gate
    gate = quota_gate()  # caller's shared identity/policy; never create a per-arm quota
    settings = {**retry_settings(),
                "MSWEA_SILENT_STARTUP": "1", "PYTHON_DOTENV_DISABLED": "1",
                "MSWEA_GLOBAL_CONFIG_DIR": str(runtime_path(bundle / "mini-config"))}
    for key, value in settings.items():
        if key in os.environ:
            require(os.environ[key] == value, "conflicting explicit quota/retry/import configuration: " + key)
    os.environ.update(settings)
    import dotenv
    original = dotenv.load_dotenv
    dotenv.load_dotenv = lambda *a, **k: False
    try:
        sys.path.insert(0, str(MINI.parent))
        import minisweagent
        require(Path(minisweagent.__file__).resolve() == MINI / "__init__.py"
                and minisweagent.__version__ == "2.4.6", "unsupported Mini version/source")
        from minisweagent.agents.default import DefaultAgent
        trusted_import("quota", BASE / "quota.py")
        model_module = trusted_import("free_tier_model", BASE / "free_tier_model.py")
        model_module.RetryPolicy.from_env()  # validate defaults before any possible dispatch
        from quota import RequestGate
        gate = RequestGate.from_env()
        # Validate/create durable private metadata before paid dispatch, not reserve.
        with gate._locked():
            pass
        class ReviewAgent(DefaultAgent):
            def handle_uncaught_exception(self, error):
                return record_sanitized_exception(self, error)

        _LOADED = ReviewAgent, model_module.FreeTierModel
    finally:
        dotenv.load_dotenv = original
    return _LOADED

def validate_script(script):
    """Practical shape checks, not a security proof; runtime isolation is mandatory."""
    require(isinstance(script, str) and 0 < len(script.encode()) <= 16384, "script must be small Python")
    tree = ast.parse(script)
    nodes = list(ast.walk(tree))
    assertions = [node for node in nodes if isinstance(node, ast.Assert)]
    markers = [node for node in assertions if isinstance(node.msg, ast.Constant) and node.msg.value == MARKER]
    require(len(markers) == 1 and script.count(MARKER) == 1, "exactly one literal marker assertion required")
    require(not any(isinstance(node, (ast.Name, ast.Attribute))
                    and (node.id if isinstance(node, ast.Name) else node.attr) == "AssertionError"
                    for node in nodes), "direct AssertionError use is forbidden")
    for assertion in assertions:
        require(not isinstance(assertion.test, ast.Constant), "constant assertion is not a reproduction")
        # Reject literal arithmetic/comparisons too, while permitting observed calls/names.
        require(any(isinstance(n, (ast.Name, ast.Call, ast.Attribute, ast.Subscript))
                    for n in ast.walk(assertion.test)), "assertion must test observed behavior")
    forbidden_modules = {"subprocess", "socket", "urllib", "http", "httpx",
                         "shutil", "builtins", "importlib", "pytest", "unittest", "ctypes"}
    forbidden_calls = {"exec", "eval", "__import__", "exit", "quit",
                       "popen", "fork", "execv", "execve", "_exit",
                       "remove", "unlink", "rmdir", "mkdir", "makedirs", "rename",
                       "chmod", "chown", "truncate", "write_text", "write_bytes", "touch",
                       "connect", "urlopen", "assertRaises", "raises"}
    aliases = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            aliases.update((n.asname or n.name.split(".")[0], n.name) for n in node.names)
        elif isinstance(node, ast.ImportFrom):
            aliases.update((n.asname or n.name, (node.module or "") + "." + n.name) for n in node.names)

    def qualified(node):
        if isinstance(node, ast.Name):
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return qualified(node.value) + "." + node.attr
        return ""

    for node in nodes:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [n.name for n in node.names]
            require(not any(n.split(".")[0] in forbidden_modules for n in names),
                    "subprocess/network/test/forgery primitives forbidden")
        if isinstance(node, ast.ExceptHandler):
            caught = list(ast.walk(node.type)) if node.type is not None else []
            require(node.type is not None and not any(
                isinstance(n, (ast.Name, ast.Attribute)) and
                (n.id if isinstance(n, ast.Name) else n.attr) in {"Exception", "BaseException", "AssertionError"}
                for n in caught), "handler could swallow marker assertion")
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else (
                node.func.attr if isinstance(node.func, ast.Attribute) else "")
            target = qualified(node.func)
            require(name not in forbidden_calls,
                    "file-changing/process/forgery primitive forbidden")
            require(target not in {"os.system", "os.replace", "os.spawn", "compile"}
                    and not target.startswith(("os.exec", "os.spawn"))
                    and target not in {"requests." + method for method in
                                       ("get", "post", "put", "patch", "delete", "head", "options", "request")},
                    "process/network/file-changing primitive forbidden")
            require(name != "open", "external file IO is not a self-contained reproduction")
            if name in {"print", "write", "writelines"}:
                require(not any(isinstance(n, ast.Constant) and isinstance(n.value, str)
                                and (MARKER in n.value or "Traceback" in n.value or "AssertionError" in n.value)
                                for n in ast.walk(node)), "forged failure output")
    return script

def parse_candidate(native_exit, *, pending=False):
    """Read ONLY trusted native exit metadata, never model content or tool stdout.

    Malformed submissions raise ValueError rather than becoming semantic abstentions.
    ``pending`` is retained for caller compatibility; absence is always None.
    """
    if native_exit is None:
        return None
    require(isinstance(native_exit, dict), "invalid native exit")
    if native_exit.get("exit_status") != "Submitted":
        return None
    value = native_exit.get("review_submission")
    if value is None:
        submission = native_exit.get("submission")
        require(isinstance(submission, str), "native submission missing JSON")
        value = parse_json(submission)
    require(isinstance(value, dict), "review submission must be an object")
    if value.get("decision") == "abstain":
        require(set(value) == {"decision", "reason"} and isinstance(value["reason"], str)
                and 0 < len(value["reason"].strip()) <= 1000, "invalid abstention")
        return value
    require(set(value) == {"decision", "semantic_assessment", "citation", "explanation", "assertion_marker", "script"},
            "candidate fields differ")
    require(value["decision"] == "candidate" and value["semantic_assessment"] == "model_assessed"
            and value["assertion_marker"] == MARKER, "candidate classification invalid")
    citation = value["citation"]
    require(isinstance(citation, dict) and set(citation) == {"path", "lines", "evidence"}, "missing public citation")
    require(isinstance(citation["path"], str) and isinstance(citation["lines"], str), "invalid citation types")
    path = Path(citation["path"])
    require(not path.is_absolute() and ".." not in path.parts and bool(path.parts)
            and not any(re.search(r"(^test|test[s_]?\.|gold|grader|dataset|\.git)", p, re.I) for p in path.parts),
            "citation must be public source/docs, not tests/gold")
    require(re.fullmatch(r"[1-9][0-9]*-[1-9][0-9]*", citation["lines"])
            and isinstance(citation["evidence"], str) and 0 < len(citation["evidence"]) <= 2000
            and "\x00" not in citation["evidence"]
            and isinstance(value["explanation"], str) and value["explanation"].strip(), "citation/explanation invalid")
    first, last = map(int, citation["lines"].split("-"))
    require(first <= last, "citation line range reversed")
    validate_script(value["script"])
    return value

def _reproduction_matches(candidate, replay):
    text = replay.get("output", "")
    citation = replay.get("citation_check")
    return (isinstance(citation, dict) and citation.get("evidence_found") is True
            and type(replay.get("returncode")) is int and replay["returncode"] == 1
            and not replay.get("setup_errors", True) and not replay.get("exception_info")
            and replay.get("output_truncated", False) is False
            and replay.get("truncated", False) is False
            and replay.get("command_completed", True) is True
            and replay.get("reason_code") in (None, "complete", "container_command_error")
            and replay.get("script_unchanged") is True
            and replay.get("script_sha256") == digest(candidate["script"].encode())
            and text.rstrip().endswith("AssertionError: " + MARKER)
            and "Traceback (most recent call last):" in text
            and "ImportError" not in text and "ModuleNotFoundError" not in text)

def structural_gate(candidate, replays):
    """This is NOT semantic confirmation; forged or malicious reproductions remain untrusted."""
    valid = candidate.get("decision") == "candidate" and len(replays) == 2
    restores = set()
    for replay in replays:
        restores.add(replay.get("restore_id"))
        valid = valid and _reproduction_matches(candidate, replay)
    valid = bool(valid and len(restores) == 2 and None not in restores)
    return {"structural_gate_passed": valid, "semantic_assessment": "model_assessed",
            "trusted_semantic_oracle": False, "action": "keep_A", "repair_authorized": False,
            "status": "untrusted_reproduced_candidate" if valid else "abstain_keep_A"}

def ledger_counts(gate):
    # Snapshot under the same lock as concurrent dispatch writers (no torn reads).
    with gate._locked() as (stream, _state):
        stream.seek(0)
        events = [parse_json(line) for line in stream.read().splitlines()]
    return {key: sum(e.get("event") == event for e in events)
            for key, event in (("reservations", "reservation"), ("responses", "response"), ("errors", "error"))}

_HEALTH_CODES = {"command_timeout", "host_timeout", "command_execution_unconfirmed",
                 "command_collection_error"}
# RateLimitError stays campaign-fatal: native labels cannot distinguish daily caps.
_TRANSIENT_ERRORS = {"ServiceUnavailableError", "APIConnectionError", "Timeout",
                     "InternalServerError"}

def _health_code(box):
    code = getattr(box, "health_reason_code", None)
    if code is not None:
        return code if code in _HEALTH_CODES else "task_tool_failure"
    for check in reversed(box.checks):
        if (code := check.get("reason_code")) in _HEALTH_CODES:
            return code
    return "task_tool_failure"

def _tool_failure(box):
    # Fixed record: never copy an exception, command output, or arbitrary reason.
    return {"decision": "none", "stop_reason": "task_tool_failure",
            "failure_code": _health_code(box)}

def review_loop(agent, box, *, exceptions=None):
    """Policy controller shared with the offline runtime boundary tests."""
    from .pilot_policy import review_loop as controlled_loop
    return controlled_loop(agent, box, exceptions=exceptions)


@dataclass
class _ReviewState:
    """Mutable task state shared across execution and best-effort finalization."""

    directory: Path
    patch: bytes
    context: list
    config: dict
    model_config: dict
    start: float = field(default_factory=time.monotonic)
    candidate: dict = field(default_factory=lambda: {"decision": "none", "stop_reason": "runtime_error"})
    replays: list = field(default_factory=list)
    checks: list = field(default_factory=list)
    finalization_errors: list = field(default_factory=list)
    messages: list = field(default_factory=list)
    agent: object = None
    model: object = None
    gate: object = None
    before: object = None
    after: object = None
    error: object = None
    failure_stage: object = None
    failure_code: object = None
    task_failure_eligible: bool = False
    sandbox_audits: list = field(default_factory=list)
    rejection_reason: object = None
    accounting_error: object = None
    replay_index: object = None
    events: object = None
    clock_events: object = None
    stage: str = "runtime_imports"
    budget: dict = field(default_factory=dict)
    accounting: dict = field(default_factory=dict)

def _collect_checks(state, box, source_stage, index=None):
    # Copy each sandbox exactly once, after __exit__ (or failed __enter__).
    # Never alias the review sandbox's mutable list and extend it with replays.
    for check in box.checks:
        state.checks.append({**deepcopy(check), "source_stage": source_stage, "replay_index": index})
    from .pilot_investigation import sandbox_audit
    state.sandbox_audits.append(sandbox_audit(box, source_stage, index))
    if box.health_fault:
        code = _health_code(box)
        # Only structured command faults, at a command-executing stage, can
        # authorize task-local handling. Arbitrary ValueError is never enough.
        if state.error is None and state.stage in {"review_loop", "review_sandbox_exit",
                                                  "replay_execution", "replay_sandbox_exit"}:
            state.task_failure_eligible = code in _HEALTH_CODES
            state.failure_code = code
            state.error, state.failure_stage = "RuntimeError", state.stage
        state.candidate = _tool_failure(box)


def _finalization_fault(state, exc, source_stage, *, accounting_fault=False):
    label = sanitized_error_label(exc)
    state.finalization_errors.append({"error": label, "failure_stage": source_stage})
    if accounting_fault and state.accounting_error is None:
        state.accounting_error = label
    if state.error is None:
        state.error, state.failure_stage = label, source_stage

def _dispatch_usage_accounted(state):
    """Prove one terminal failed query, without claiming a response or known cost."""
    used = state.budget.get("logical_queries_used")
    accounting, events = state.accounting, state.events
    if (type(used) is not int or not 1 <= used <= POLICY["max_queries_per_seed"]
            or not state.task_failure_eligible
            or state.failure_stage != "review_loop"
            or state.failure_code != "provider_transient_exhausted"
            or state.error not in _TRANSIENT_ERRORS
            or accounting.get("response_accounting_complete") is not False
            or accounting.get("logical_model_queries") != used
            or type(accounting.get("provider_responses_recorded")) is not int
            or accounting["provider_responses_recorded"] != used - 1
            or not isinstance(events, list) or not events or len(events) % 2):
        return False
    physical = accounting.get("physical_gate_counters", {})
    before, after = physical.get("before"), physical.get("after")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    keys = ("reservations", "responses", "errors")
    for snapshot in (before, after):
        if (any(type(snapshot.get(k)) is not int or snapshot[k] < 0 for k in keys)
                or snapshot["reservations"] < snapshot["responses"] + snapshot["errors"]):
            return False
    if any(after[k] < before[k] for k in keys):
        return False
    query, attempt, reservation, responded = 1, 0, 0, False
    counts = dict.fromkeys(keys, 0)
    for start, outcome in zip(events[::2], events[1::2]):
        if not isinstance(start, dict) or not isinstance(outcome, dict):
            return False
        identity = ("query_index", "attempt_number", "reservation")
        if (any(type(start.get(k)) is not int or start[k] < 1 for k in identity)
                or any(type(outcome.get(k)) is not int or outcome[k] != start[k] for k in identity)
                or start.get("event") != "reservation"
                or not before["reservations"] < start["reservation"] <= after["reservations"]
                or start["reservation"] <= reservation):
            return False
        if responded:
            query, attempt, responded = query + 1, 0, False
        if start["query_index"] != query or start["attempt_number"] != attempt + 1 or query > used:
            return False
        attempt, reservation = start["attempt_number"], start["reservation"]
        label = outcome.get("event")
        if label == "response" and query < used:
            responded = True
            counts["responses"] += 1
        elif (label == "error" and isinstance(outcome.get("error_type"), str)
              and outcome["error_type"] in _TRANSIENT_ERRORS):
            counts["errors"] += 1
        else:
            return False
        counts["reservations"] += 1
    return (query == used and not responded and events[-1].get("error_type") == state.error
            and counts["responses"] == used - 1
            and accounting.get("pilot_dispatch_counters") == counts
            and all(after[k] - before[k] >= counts[k] for k in keys))

def _failure_classification(state):
    """Fail closed; only verified command/provider/public-import faults are task-local.

    Unknown invoice costs and billable retries remain unknown, not fabricated
    accounting faults. Durable dispatch/outcome and logical accounting must work.
    """
    if state.finalization_errors:
        return "campaign", "finalization_failure"
    if state.accounting_error is not None:
        return "campaign", "accounting_failure"
    clocks, complete = _quota_clock_events(state.model)
    if not complete or any(c["event"] == "clock_error" for c in clocks):
        return "campaign", "quota_clock_error"
    if any(a["unsafe_isolation"] or not a["isolation_verified"] for a in state.sandbox_audits):
        return "campaign", "isolation_check_failed"
    if any(not a["cleanup_verified"] or not a["containment_verified"] for a in state.sandbox_audits):
        return "campaign", "cleanup_failed"
    if state.accounting:
        counters = state.accounting.get("pilot_dispatch_counters", {})
        values = [counters.get(k) for k in ("reservations", "responses", "errors")]
        if (type(state.budget.get("logical_queries_used")) is not int
                or not 0 <= state.budget["logical_queries_used"] <= POLICY["max_queries_per_seed"]
                or ((state.accounting.get("response_accounting_complete") is not True
                     or state.failure_code == "provider_transient_exhausted")
                    and not _dispatch_usage_accounted(state))
                or any(type(v) is not int or v < 0 for v in values)
                or values[0] != values[1] + values[2]):
            return "campaign", "accounting_failure"
    if (state.task_failure_eligible and state.sandbox_audits
            and state.failure_stage == "public_import_preflight"
            and state.failure_code == "public_import_failed" and state.error == "PublicImportBlocked"):
        from .pilot_investigation import zero_query_block_accounted
        return (("task", state.failure_code) if zero_query_block_accounted(state)
                else ("campaign", "accounting_failure"))
    if state.error is None:
        return None, None
    if (state.task_failure_eligible and state.sandbox_audits
            and state.failure_stage in {"review_loop", "review_sandbox_exit",
                                        "replay_execution", "replay_sandbox_exit"}
            and state.failure_code in _HEALTH_CODES | {"provider_transient_exhausted"}):
        return "task", state.failure_code
    return "campaign", "runtime_failure"

def _diagnostics(state):
    clock_events, _ = _quota_clock_events(state.model)
    latest_clock_error = next((event for event in reversed(clock_events)
                               if event["event"] == "clock_error"), None)
    scope, code = _failure_classification(state)
    return {"runtime_error": state.error, "failure_stage": state.failure_stage,
            "failure_scope": scope, "failure_code": code,
            "quota_clock_error": latest_clock_error if state.error is not None else None,
            "failure_replay_index": state.replay_index if state.failure_stage and state.failure_stage.startswith("replay_") else None,
            "rejection_reason": state.rejection_reason, "accounting_error": state.accounting_error,
            "campaign_stop_required": scope == "campaign",
            "finalization_errors": deepcopy(state.finalization_errors)}

def _run_review(state, bundle, base, image):
    """Initialize trusted runtime boundaries, then review and independently replay."""
    from .pilot_runtime import Sandbox, quota_gate
    Agent, Model = runtime_imports(bundle)
    state.stage = "bundle_validation"
    load_bundle(bundle)  # recheck A/context/config bytes immediately before dispatch
    state.stage = "model_setup"
    state.model = Model(**state.model_config)
    state.model._pilot_dispatch_events = []  # own adapter events, not shared-ledger deltas
    state.model._pilot_clock_events = []
    state.stage = "ledger_before"
    state.gate = quota_gate()
    state.before = ledger_counts(state.gate)
    _run_review_sandbox(state, Agent, Sandbox, base, image)
    if not state.error and state.candidate["decision"] == "candidate":
        _run_replays(state, Sandbox, base, image)

def _run_review_sandbox(state, Agent, Sandbox, base, image):
    """Retain review checks even when sandbox entry or cleanup fails."""
    from .pilot_investigation import PublicImportBlocked
    state.stage = "review_sandbox_construct"
    box = Sandbox(image, base, state.patch)
    try:
        state.stage = "review_sandbox_enter"
        with box:
            state.stage = "review_agent_setup"
            state.agent = Agent(state.model, box, **state.config["agent"])
            state.agent.messages = deepcopy(state.context)
            state.stage = "review_loop"
            state.candidate, loop = review_loop(state.agent, box)
            if loop is not None and loop.errors:
                if not box.health_fault or len(loop.errors) != 1:
                    state.error = sanitized_error_label(loop.errors[0].kind)
                    state.failure_stage = state.stage
                    state.task_failure_eligible = (len(loop.errors) == 1
                                                  and loop.errors[0].kind in _TRANSIENT_ERRORS)
                    if state.task_failure_eligible:
                        state.failure_code = "provider_transient_exhausted"
                        state.candidate = {"decision": "none", "stop_reason": "task_tool_failure",
                                           "failure_code": state.failure_code}
            if state.candidate["stop_reason"] == "invalid_submission":
                state.rejection_reason = "invalid_submission"
            if state.candidate["decision"] == "candidate":
                state.stage = "candidate_artifact"
                baseline.write_new(state.directory / "reproduction.py", state.candidate["script"].encode())
                (state.directory / "reproduction.py").chmod(0o444)
            state.stage = "review_sandbox_exit"
    except PublicImportBlocked as exc:
        if type(exc) is not PublicImportBlocked or state.stage != "review_sandbox_enter":
            raise
        state.error, state.failure_stage = sanitized_error_label(exc), exc.failure_stage
        state.task_failure_eligible, state.failure_code = True, exc.failure_code
        state.candidate = {"decision": "none", "stop_reason": "environment_blocked",
                           "failure_code": exc.failure_code}
    finally:
        _collect_checks(state, box, "review")

def _run_replays(state, Sandbox, base, image):
    """Keep partial replay evidence and distinguish rejection from infrastructure faults."""
    for state.replay_index in range(1, 3):
        # Retain a distinct record even when construction, entry, citation,
        # or replay raises; never lose a partially collected citation.
        replay = {"replay_index": state.replay_index, "status": "runtime_error",
                  "citation_check": None, "replay_status": "not_run"}
        state.replays.append(replay)
        state.stage = "replay_sandbox_construct"
        box = Sandbox(image, base, state.patch)
        try:
            state.stage = "replay_sandbox_enter"
            with box:
                state.stage = "replay_citation"
                replay["citation_check"] = box.citation(state.candidate)
                if replay["citation_check"].get("evidence_found") is not True:
                    # Do not trust arbitrary reason strings from evidence.
                    state.rejection_reason = "citation_evidence_not_found"
                    replay["status"] = "candidate_rejected"
                else:
                    state.stage = "replay_execution"
                    replay.update(box.replay(state.candidate["script"]))
                    replay["status"] = ("reproduced_candidate" if _reproduction_matches(state.candidate, replay)
                                        else "passing_reproduction" if replay.get("returncode") == 0
                                        else "replay_non_assertion_failure")
                    replay["replay_status"] = replay["status"]
                    if replay.get("exception_info") and not box.health_fault:
                        raise RuntimeError("replay infrastructure fault")
                    if replay["status"] != "reproduced_candidate" and state.rejection_reason is None:
                        state.rejection_reason = replay["status"]
                state.stage = "replay_sandbox_exit"
        except Exception as exc:
            replay.update(status="runtime_error", runtime_error=sanitized_error_label(exc),
                          failure_stage=state.stage)
            raise
        finally:
            _collect_checks(state, box, "replay", state.replay_index)
        if box.health_fault or replay["status"] == "candidate_rejected":
            break

def _checkpoint(state):
    # Durable checkpoints precede ledger reads, pricing, metrics, and native
    # serialization. All names are new; no existing snapshot is overwritten.
    for name, value in (("checks.json", state.checks), ("failure-checkpoint.json", _diagnostics(state)),
                        ("candidate.json", state.candidate), ("replays.json", state.replays)):
        try:
            baseline.write_new(state.directory / name, json_bytes(value))
        except Exception as exc:
            _finalization_fault(state, exc, "diagnostic_checkpoint")

def _accounting_snapshot(state, pricing):
    """Snapshot task usage and distinct ledger/adapter counters without inventing costs."""
    from .metrics import TOKEN_FIELDS, phase_metrics
    from .pilot_runtime import usage_priced_cost
    state.messages = state.agent.messages if state.agent else state.context
    queries = state.agent.n_calls if state.agent else 0
    if type(queries) is not int or queries < 0:
        queries = None
    state.budget = {
        "logical_query_limit": POLICY["max_queries_per_seed"],
        "logical_queries_used": queries,
        "logical_queries_remaining": (POLICY["max_queries_per_seed"] - queries
                                      if queries is not None else None),
        "termination_scope": "task", "unspent_queries_transferable": False,
        "finalization_slots": POLICY["finalization_queries"],
        "invalid_submission_attempts": sum(c.get("kind") == "submission_denial" for c in state.checks),
        "inspection_phase_queries": (min(queries, POLICY["max_queries_per_seed"] - POLICY["finalization_queries"])
                                     if queries is not None else None),
        "submission_only_phase_queries": (max(0, queries - POLICY["max_queries_per_seed"] + POLICY["finalization_queries"])
                                          if queries is not None else None),
        "note": "Unspent task queries are not transferable; logical limits do not cap SDK retries."}
    try:
        state.accounting = phase_metrics(state.messages[len(state.context):], logical_queries=queries,
                                   elapsed_seconds=time.monotonic() - state.start)
    except Exception as exc:
        _finalization_fault(state, exc, "phase_metrics", accounting_fault=True)
        state.accounting = {"logical_model_queries": queries, "cost_known": False, "cost_usd": None,
                      "known_cost_subtotal_usd": None, "response_accounting_complete": False,
                      "provider_responses_recorded": None, "assistant_responses": None,
                      "format_error_responses": None, "responses": [],
                      "usage": {key: None for key in TOKEN_FIELDS},
                      "sdk_dispatch_reservations": None, "billable_retries": None,
                      "billable_retries_reconciled": False, "actual_eligibility": "unknown",
                      "elapsed_seconds": time.monotonic() - state.start}
    if state.gate is not None:
        try:
            state.after = ledger_counts(state.gate)
        except Exception as exc:
            _finalization_fault(state, exc, "ledger_after", accounting_fault=True)
    state.accounting["physical_gate_counters"] = {"before": state.before, "after": state.after,
        "delta": ({k: state.after[k] - state.before[k] for k in state.after}
                  if state.before is not None and state.after is not None else None),
        "attribution": "shared concurrent ledger deltas may include other callers; not pilot-only dispatch counts"}
    try:
        state.events = deepcopy(state.model._pilot_dispatch_events) if state.model is not None else []
        counters = {
            key: sum(event["event"] == label for event in state.events)
            for key, label in (("reservations", "reservation"), ("responses", "response"), ("errors", "error"))}
    except Exception as exc:
        _finalization_fault(state, exc, "dispatch_accounting", accounting_fault=True)
        state.events = None
        counters = {key: None for key in ("reservations", "responses", "errors")}
    state.clock_events, clock_complete = _quota_clock_events(state.model)
    state.accounting["quota_clock_summary"] = {
        "recoveries": sum(event["event"] == "clock_recovered" for event in state.clock_events)
                      if clock_complete else None,
        "errors": sum(event["event"] == "clock_error" for event in state.clock_events)
                  if clock_complete else None,
        "telemetry_complete": clock_complete,
        "attribution": "this model's own quota clock events; not shared-ledger or provider counts",
    }
    state.accounting["pilot_dispatch_counters"] = counters
    state.accounting["dispatch_event_attribution"] = (
        "this model's own durable reservation-linked adapter events; shared-ledger deltas are separate; "
        "not HTTP request counts or invoice charges")
    try:
        state.accounting.update(usage_priced_cost(state.accounting, pricing))
    except Exception as exc:
        _finalization_fault(state, exc, "usage_pricing", accounting_fault=True)
        state.accounting.update(actual_usage_priced_cost_usd=None, billing_cost_usd=None, pricing=None)
    state.accounting["failed_dispatch_billing"] = "unknown; not discounted by cache scenarios"
    state.accounting["task_budget_summary"] = state.budget

def _persist_result(state, iid, image):
    """Persist native artifacts and report sanitized finalization failures."""
    try:
        trajectory = state.agent.serialize() if state.agent else {"messages": state.messages, "info": {}}
        trajectory["instance_id"] = iid
        trajectory.setdefault("info", {})["pilot_review_only"] = True
    except Exception as exc:
        _finalization_fault(state, exc, "trajectory_serialization")
        trajectory = {"instance_id": iid, "messages": state.messages, "info": {"pilot_review_only": True}}
    gate_result = structural_gate(state.candidate, state.replays)
    if state.candidate["decision"] == "candidate" and not gate_result["structural_gate_passed"] and not state.error:
        state.rejection_reason = state.rejection_reason or "structural_gate_failed"
    state.accounting["accounting_error"] = state.accounting_error
    for name, value, write_stage in (("review.traj.json", trajectory, "trajectory_write"),
                                     ("accounting.json", state.accounting, "accounting_write"),
                                     ("dispatch-events.json", state.events, "dispatch_events_write"),
                                     ("clock-events.json", state.clock_events, "clock_events_write")):
        try:
            baseline.write_new(state.directory / name, json_bytes(value))
        except Exception as exc:
            _finalization_fault(state, exc, write_stage, accounting_fault=name == "accounting.json")
    scope, failure_code = _failure_classification(state)
    review_stop_reason = ("runtime_error" if scope == "campaign" else "environment_blocked"
                          if scope == "task" and failure_code == "public_import_failed" else "task_tool_failure"
                          if scope == "task" else "candidate_rejected"
                          if state.rejection_reason and state.candidate["decision"] == "candidate"
                          else state.candidate["stop_reason"])
    state.accounting["accounting_error"] = state.accounting_error
    result = {"instance_id": iid, "candidate": state.candidate, "replays": state.replays,
              "gate": gate_result, **_diagnostics(state), "stop_reason": review_stop_reason,
              "review_stop_reason": review_stop_reason,
              "submission_stop_reason": state.candidate["stop_reason"],
              "submission_query_index": state.candidate.get("submission_query_index"),
              "task_budget_summary": state.budget,
              "unsubmitted_probe_status": "not_assessed",
              "accounting": state.accounting, "image_id": image, "A_sha256": digest(state.patch)}
    for name, write_stage in (("failure-diagnostics.json", "failure_diagnostics_write"),
                              ("result.json", "result_write")):
        try:
            baseline.write_new(state.directory / name, json_bytes(_diagnostics(state) if name == "failure-diagnostics.json" else result))
        except Exception as exc:
            _finalization_fault(state, exc, write_stage)
            result.update(_diagnostics(state), stop_reason="runtime_error", review_stop_reason="runtime_error")
    return result

def review_one(bundle, iid, base, image, output, pricing):
    manifest, _rows = load_bundle(bundle)
    overrides = frozen_model_overrides(bundle, manifest)
    seed = bundle / "seeds" / iid
    patch = read_regular(seed / "A.patch")
    context = read_json(seed / "review-context.json")
    config = read_json(seed / "native-config.json")
    model_config = effective_model_config(config, overrides)
    directory = output / iid
    directory.mkdir(exist_ok=False)
    baseline.write_new(directory / "effective-model-config.json", json_bytes(model_config))
    state = _ReviewState(directory, patch, context, config, model_config)
    try:
        _run_review(state, bundle, base, image)
    except Exception as exc:
        if state.error is None:
            state.error, state.failure_stage = sanitized_error_label(exc), state.stage
        if state.stage == "ledger_before":
            state.accounting_error = sanitized_error_label(exc)
        if state.replay_index is not None and state.replays[-1]["status"] == "runtime_error":
            state.replays[-1].update(runtime_error=sanitized_error_label(exc), failure_stage=state.stage)
    finally:
        _checkpoint(state)
        _accounting_snapshot(state, pricing)
        result = _persist_result(state, iid, image)
    return result
