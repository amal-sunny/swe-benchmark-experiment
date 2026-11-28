"""Fixed public-import probes and narrowly recoverable environment blocks.

The probe is controller-authored Python 3.5-compatible text, executed ONLY in
Docker as the review UID/cwd/environment. Neither task text nor dataset labels
select import statements, and no project imports run on the host.
"""
from .common import ResearchError, parse_json, require


class PublicImportBlocked(ResearchError):
    """Only a completed, protocol-checked public-import failure raises this."""

    failure_code = "public_import_failed"
    failure_stage = "public_import_preflight"

    def __init__(self):
        super().__init__("unprivileged public project import preflight failed")


# Repository layout -> explicit public import paths. This is intentionally not
# a dependency/suite health claim. Astropy's known public modeling API is checked
# in addition to its root; root import exercises astropy.tests.runner naturally.
PUBLIC_PROJECT_PROBES = (
    (("django",), ("django",)),
    (("sympy",), ("sympy",)),
    (("src/_pytest", "_pytest", "pytest.py", "src/pytest", "src/pytest.py"), ("pytest",)),
    (("sklearn",), ("sklearn",)),
    (("requests", "src/requests"), ("requests",)),
    (("astropy",), ("astropy", "astropy.modeling")),
    (("xarray",), ("xarray",)),
)
PROBE_PREFIX = "PILOT_PUBLIC_IMPORTS_V1 "
PUBLIC_IMPORT_PROBE = """import importlib, json, pathlib, sys
probes = %r
root = pathlib.Path('/testbed')
planned = [module for paths, modules in probes
           if any((root / path).exists() for path in paths) for module in modules]
report = {'planned_public_imports': planned, 'checked_public_imports': [],
          'status': 'ok' if planned else 'not_applicable', 'failed_public_import': None}
for module in planned:
    print('checking public import ' + module, flush=True)
    try:
        importlib.import_module(module)
    except Exception:
        report.update(status='failed', failed_public_import=module)
        print(%r + json.dumps(report), flush=True)
        sys.exit(1)
    report['checked_public_imports'].append(module)
print(%r + json.dumps(report), flush=True)
""" % (PUBLIC_PROJECT_PROBES, PROBE_PREFIX, PROBE_PREFIX)


def public_import_report(result):
    """Validate fixed probe protocol; arbitrary command errors are not known blocks."""
    line = result.get("output", "").strip().split("\n")[-1]
    require(line.startswith(PROBE_PREFIX), "public import preflight protocol failure")
    report = parse_json(line[len(PROBE_PREFIX):])
    require(isinstance(report, dict) and set(report) == {
        "planned_public_imports", "checked_public_imports", "status", "failed_public_import"},
        "public import preflight protocol failure")
    planned, checked = report["planned_public_imports"], report["checked_public_imports"]
    allowed = [module for _, modules in PUBLIC_PROJECT_PROBES for module in modules]
    require(isinstance(planned, list) and isinstance(checked, list)
            and all(isinstance(module, str) and module in allowed for module in planned)
            and planned == [module for _, modules in PUBLIC_PROJECT_PROBES
                            if modules[0] in planned for module in modules]
            and checked == planned[:len(checked)], "public import preflight paths invalid")
    failed = report["failed_public_import"]
    if report["status"] == "failed":
        require(len(checked) < len(planned) and failed == planned[len(checked)]
                and result["returncode"] == 1, "public import failure protocol invalid")
    else:
        require(report["status"] == ("ok" if planned else "not_applicable")
                and failed is None and checked == planned and result["returncode"] == 0,
                "public import success protocol invalid")
    return report


def check_public_imports(box, quote):
    """Run after A is read-only; retain bounded output even on protocol/exec faults."""
    health = box.execute({"command": "python -B -c " + quote(PUBLIC_IMPORT_PROBE)})
    check = {"kind": "unprivileged_import_preflight", "coverage": "fixed public paths only; not all dependencies",
             **health}
    box.checks.append(check)
    require(not health.get("exception_info") and health.get("output_truncated", False) is False
            and health.get("command_completed", True) is True and not box.health_fault,
            "unprivileged public import preflight execution failed")
    report = public_import_report(health)
    check["public_imports"] = report
    if report["status"] == "failed":
        check["failure_code"] = PublicImportBlocked.failure_code
        raise PublicImportBlocked()


def sandbox_audit(box, source_stage, index=None):
    """Verify recorded mount/containment/cleanup evidence, not exception spelling."""
    cleanups = [c for c in box.checks if c.get("kind") == "cleanup"]
    mounts = [c for c in box.checks if c.get("kind") == "container_mount_check"]
    isolated, unsafe = bool(mounts), False
    for check in mounts:
        try:
            if (check.get("returncode") == 0 and not check.get("exception_info")
                    and check.get("output_truncated", False) is False
                    and check.get("command_completed", True) is True):
                declared = parse_json(check.get("output", ""))
                isolated = isolated and declared == []
                unsafe = unsafe or declared != []
            else:
                isolated = False
        except (ValueError, TypeError):
            isolated = False
    from .pilot_review import _health_code
    return {
        "source_stage": source_stage, "replay_index": index,
        "isolation_verified": isolated, "unsafe_isolation": unsafe,
        "containment_verified": not box.health_fault or any(
            c.get("kind") == "untrusted_command" and c.get("reason_code") == _health_code(box)
            and c.get("containment_source") == "container_removed"
            and c.get("cleanup_succeeded") is True for c in box.checks),
        "cleanup_verified": bool(cleanups) and all(
            c.get("cleanup_succeeded") is True and c.get("returncode") == 0
            and not c.get("exception_info") and c.get("output_truncated", False) is False
            and c.get("command_completed", True) is True for c in cleanups)}


def zero_query_block_accounted(state):
    """A setup block cannot excuse unknown/missing ledger or dispatch accounting."""
    accounting = state.accounting
    counters = accounting.get("pilot_dispatch_counters", {})
    physical = accounting.get("physical_gate_counters", {})
    before, after = physical.get("before"), physical.get("after")
    keys = ("reservations", "responses", "errors")
    if (state.agent is not None or state.events != []
            or type(state.budget.get("logical_queries_used")) is not int
            or state.budget["logical_queries_used"] != 0
            or type(accounting.get("logical_model_queries")) is not int
            or accounting["logical_model_queries"] != 0
            or type(accounting.get("provider_responses_recorded")) is not int
            or accounting["provider_responses_recorded"] != 0
            or accounting.get("response_accounting_complete") is not True
            or accounting.get("cost_known") is not True or accounting.get("cost_usd") != 0
            or accounting.get("known_cost_subtotal_usd") != 0 or accounting.get("responses") != []
            or accounting.get("actual_usage_priced_cost_usd") != 0
            or any(type(counters.get(key)) is not int or counters[key] != 0 for key in keys)
            or not isinstance(before, dict) or not isinstance(after, dict)):
        return False
    for snapshot in (before, after):
        if (any(type(snapshot.get(key)) is not int or snapshot[key] < 0 for key in keys)
                or snapshot["reservations"] < snapshot["responses"] + snapshot["errors"]):
            return False
    return all(after[key] >= before[key] for key in keys)
