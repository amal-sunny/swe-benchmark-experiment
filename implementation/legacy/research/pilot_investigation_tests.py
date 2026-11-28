"""Offline investigation/preflight fixtures; never launch Docker or project imports."""
import ast
import builtins
from contextlib import contextmanager
import importlib
import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from . import pilot, pilot_investigation as investigation, pilot_review as review, pilot_runtime as runtime
from . import test_pilot_failures as failures
from .common import ResearchError, digest
from .pilot_tests import candidate, replay

REAL_SANDBOX = runtime.Sandbox


def result(rc=0, output=""):
    return dict(returncode=rc, output=output, exception_info=None, output_truncated=False,
                command_completed=True, elapsed_seconds=0,
                reason_code="complete" if rc == 0 else "container_command_error")


def import_result(*, failed=None, modules=("astropy", "astropy.modeling")):
    modules = list(modules)
    report = dict(planned_public_imports=modules,
                  checked_public_imports=modules[:modules.index(failed)] if failed else modules,
                  status="failed" if failed else "ok" if modules else "not_applicable",
                  failed_public_import=failed)
    return result(1 if failed else 0, investigation.PROBE_PREFIX + json.dumps(report))


@contextmanager
def first_import_block(root, *, cleanup_failure=False, _fake=failures.fake_review, **kwargs):
    """Use actual sandbox entry/setup/exit for task one; all Docker replies are fixed."""
    with _fake(root, **kwargs) as state:
        FakeBox = runtime.Sandbox
        def factory(*args):
            if state.boxes:
                return FakeBox(*args)
            box = REAL_SANDBOX("sha256:" + "a" * 64, "a" * 40, b"A")
            state.boxes.append(box)
            return box
        def host(argv, **_kwargs):
            if argv[1] == "inspect":
                return result(output="[]")
            if argv[1] == "rm":
                return result(1 if cleanup_failure else 0)
            if argv[1] == "exec":
                if "--user" in argv:
                    return import_result(failed="astropy.modeling") if "python -B -c " in argv[-1] else result()
                if "rev-parse" in argv:
                    return result(output="a" * 40)
                if "sha256sum" in argv:
                    return result(output=digest(b"A"))
            return result()
        with patch.object(runtime, "Sandbox", side_effect=factory), patch.object(runtime, "host", side_effect=host):
            yield state


class PublicImportProbeTests(unittest.TestCase):
    def run_probe(self, paths, *, fail=None):
        observed = []
        def load(name):
            observed.append(name)
            if name == fail:
                raise ImportError("PRIVATE_IMPORT_EXCEPTION")
        with patch.object(Path, "exists", lambda path: str(path) in {"/testbed/" + p for p in paths}), \
             patch.object(importlib, "import_module", side_effect=load), patch.object(builtins, "print") as output:
            if fail:
                with self.assertRaises(SystemExit) as caught:
                    exec(investigation.PUBLIC_IMPORT_PROBE, {})
                self.assertEqual(caught.exception.code, 1)
            else:
                exec(investigation.PUBLIC_IMPORT_PROBE, {})
        text = "\n".join(call.args[0] for call in output.call_args_list)
        self.assertNotIn("PRIVATE_IMPORT_EXCEPTION", text)
        return observed, investigation.public_import_report(result(1 if fail else 0, text))

    def test_fixed_layouts_import_only_public_allowlisted_paths_not_suites(self):
        for paths, modules in investigation.PUBLIC_PROJECT_PROBES:
            for path in paths:
                with self.subTest(path=path):
                    observed, report = self.run_probe([path])
                    self.assertEqual(observed, list(modules))
                    self.assertEqual(report["checked_public_imports"], list(modules))
                    self.assertEqual(report["status"], "ok")
        ast.parse(investigation.PUBLIC_IMPORT_PROBE, feature_version=(3, 5))
        self.assertNotIn("sys.argv", investigation.PUBLIC_IMPORT_PROBE)
        self.assertNotIn("pytest.main", investigation.PUBLIC_IMPORT_PROBE)
        observed, report = self.run_probe(["unknown", "tests", "gold", "grader"])
        self.assertEqual(observed, [])
        self.assertEqual(report["status"], "not_applicable")

    def test_astropy_root_and_modeling_failures_preserve_explicit_partial_coverage(self):
        for failed, checked in (("astropy", []), ("astropy.modeling", ["astropy"])):
            with self.subTest(failed=failed):
                observed, report = self.run_probe(["astropy"], fail=failed)
                self.assertEqual(report["status"], "failed")
                self.assertEqual(report["checked_public_imports"], checked)
                self.assertEqual(report["failed_public_import"], failed)
                self.assertEqual(observed, checked + [failed])

    def test_only_completed_protocol_checked_import_failure_is_a_known_block(self):
        box = REAL_SANDBOX("sha256:" + "a" * 64, "a" * 40, b"A")
        with patch.object(box, "execute", return_value=import_result(failed="astropy")), \
             self.assertRaises(investigation.PublicImportBlocked):
            investigation.check_public_imports(box, shlex.quote)
        self.assertEqual(box.checks[-1]["failure_code"], "public_import_failed")
        invalid = [result(1, "ImportError: unclassified"), result(0, "no protocol"),
                   dict(import_result(failed="astropy"), output_truncated=True),
                   dict(import_result(failed="astropy"), exception_info="host_timeout"),
                   dict(import_result(failed="astropy"), command_completed=False),
                   dict(import_result(failed="astropy"), returncode=125)]
        for reply in invalid:
            with self.subTest(reply=reply), patch.object(box, "execute", return_value=reply):
                try:
                    investigation.check_public_imports(box, shlex.quote)
                except ResearchError as exc:
                    self.assertIsNot(type(exc), investigation.PublicImportBlocked)
                else:
                    self.fail("unclassified setup fault was accepted")

    def test_task_labels_or_partial_probe_plans_cannot_select_other_imports(self):
        invalid = [import_result(failed="grader.hidden", modules=("grader.hidden",)),
                   import_result(failed="astropy", modules=("astropy",)),
                   import_result(failed="astropy.modeling", modules=("astropy.modeling",)),
                   import_result(failed="pytest", modules=("pytest", "pytest"))]
        for reply in invalid:
            box = REAL_SANDBOX("sha256:" + "a" * 64, "a" * 40, b"A")
            with self.subTest(reply=reply), patch.object(box, "execute", return_value=reply):
                try:
                    investigation.check_public_imports(box, shlex.quote)
                except ResearchError as exc:
                    self.assertIsNot(type(exc), investigation.PublicImportBlocked)
                else:
                    self.fail("untrusted import selection was accepted")
        self.assertEqual([module for _, modules in investigation.PUBLIC_PROJECT_PROBES for module in modules],
                         ["django", "sympy", "pytest", "sklearn", "requests", "astropy", "astropy.modeling", "xarray"])

    def test_actual_setup_probes_only_after_freeze_with_review_uid_cwd_and_clean_environment(self):
        calls = []
        box = REAL_SANDBOX("sha256:" + "a" * 64, "a" * 40, b"A")
        def dispatch(argv, **_kwargs):
            calls.append(argv)
            if "--user" in argv:
                self.assertTrue(any("chmod -R a-w /testbed" in arg for call in calls for arg in call))
                self.assertEqual(argv[argv.index("--user") + 1], "65534:65534")
                self.assertEqual(argv[argv.index("--workdir") + 1], "/testbed")
                self.assertEqual(argv[argv.index("env"):argv.index("timeout")], runtime.CLEAN_ENV)
                if argv[-1].startswith("python -B -c "):
                    self.assertEqual(shlex.split(argv[-1])[-1], investigation.PUBLIC_IMPORT_PROBE)
                    return import_result()
            if "rev-parse" in argv:
                return result(output="a" * 40)
            if "sha256sum" in argv:
                return result(output=digest(b"A"))
            return result()
        with patch.object(runtime, "host", side_effect=dispatch):
            box.setup()
        self.assertFalse(any("os.chmod" in arg or "chmod 0" in arg for call in calls for arg in call))
        check = box.checks[-1]
        self.assertEqual(check["kind"], "unprivileged_import_preflight")
        self.assertEqual(check["public_imports"]["checked_public_imports"], ["astropy", "astropy.modeling"])
        self.assertIn("not all dependencies", check["coverage"])


class EnvironmentBlockTests(unittest.TestCase):
    def test_live_preflight_retains_safe_task_block_and_checks_next_public_project(self):
        rows = [{"eligible": True, "instance_id": iid} for iid in
                ("astropy__astropy-12907", "django__django-11999")]
        tasks = {row["instance_id"]: {"base_commit": "a" * 40} for row in rows}
        def config(path):
            iid = path.parent.name
            return {"environment": {"image": ("docker.io/swebench/sweb.eval.x86_64."
                                               + iid.replace("__", "_1776_") + ":latest").lower()}}
        for cleanup_failure in (False, True):
            report = {"blockers": [], "images": {}}
            with self.subTest(cleanup_failure=cleanup_failure), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with first_import_block(root, cleanup_failure=cleanup_failure) as state, \
                     patch.object(runtime.shutil, "which", return_value="offline-docker-fixture"), \
                     patch.object(runtime, "read_json", side_effect=config), \
                     patch.object(runtime, "read_regular", return_value=b"A"), \
                     patch.object(runtime, "local_image", return_value="sha256:" + "a" * 64):
                    runtime.live_preflight(root, tasks, rows, report)
            self.assertEqual(bool(report["blockers"]), cleanup_failure)
            self.assertEqual(len(report["setup_checks"]), 1 if cleanup_failure else 2)
            if not cleanup_failure:
                blocked = report["task_environment_blocks"]["astropy__astropy-12907"]
                self.assertEqual(blocked["status"], "environment_blocked")
                self.assertEqual(blocked["failure_scope"], "task")
                self.assertFalse(blocked["campaign_stop_required"])
                self.assertEqual(blocked["new_model_calls"], 0)
                self.assertTrue(blocked["audit"]["cleanup_verified"])
                self.assertEqual(len(state.boxes), 2)
            self.assertEqual(state.agents, [])
            self.assertEqual(state.models, [])

    def test_known_import_block_persists_checks_with_zero_paid_queries_and_known_zero_cost(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with first_import_block(root) as state, \
                 patch.object(review, "review_loop", side_effect=AssertionError("must not query")):
                row = review.review_one(root, "seed", "a" * 40, "image", root, None)
            self.assertEqual(state.agents, [])
            checks = json.loads((root / "seed/checks.json").read_text())
            self.assertEqual(sum(c["kind"] == "cleanup" for c in checks), 1)
            check = next(c for c in checks if c["kind"] == "unprivileged_import_preflight")
            self.assertEqual(check["public_imports"]["failed_public_import"], "astropy.modeling")
            self.assertEqual(json.loads((root / "seed/result.json").read_text()), row)
        self.assertEqual(row["runtime_error"], "PublicImportBlocked")
        self.assertEqual(row["failure_stage"], "public_import_preflight")
        self.assertEqual(row["failure_scope"], "task")
        self.assertEqual(row["failure_code"], "public_import_failed")
        self.assertEqual(row["review_stop_reason"], "environment_blocked")
        self.assertEqual(row["candidate"]["decision"], "none")
        self.assertFalse(row["campaign_stop_required"])
        accounting = row["accounting"]
        self.assertEqual(accounting["logical_model_queries"], 0)
        self.assertEqual(accounting["pilot_dispatch_counters"], dict(reservations=0, responses=0, errors=0))
        self.assertTrue(accounting["cost_known"])
        self.assertEqual(accounting["known_cost_subtotal_usd"], 0)
        self.assertEqual(accounting["actual_usage_priced_cost_usd"], 0)
        self.assertIsNone(accounting["billing_cost_usd"])

    def test_import_block_continues_campaign_but_failed_cleanup_stops_it(self):
        for cleanup_failure in (False, True):
            def fixture(root, **kwargs):
                return first_import_block(root, cleanup_failure=cleanup_failure, **kwargs)
            with self.subTest(cleanup_failure=cleanup_failure), tempfile.TemporaryDirectory() as directory, \
                 patch.object(failures, "fake_review", fixture):
                report = failures.CampaignTests().campaign(Path(directory))
            self.assertEqual(len(report["results"]), 1 if cleanup_failure else 9)
            first = report["results"][0]
            self.assertEqual(first["campaign_stop_required"], cleanup_failure)
            self.assertEqual(first["failure_code"], "cleanup_failed" if cleanup_failure else "public_import_failed")
            self.assertEqual(report["terminal_counts"]["environment_blocked"], 0 if cleanup_failure else 1)
            self.assertEqual(report["terminal_counts"]["infrastructure_failure"], int(cleanup_failure))
            self.assertEqual(report["terminal_counts"]["explicit_abstention"], 0)
            self.assertEqual(report["campaign_budget"]["logical_queries_used"], 0 if cleanup_failure else 16)

    def test_import_block_cannot_hide_ledger_or_zero_query_accounting_faults(self):
        snapshot = review._accounting_snapshot
        mutations = [lambda s: s.accounting["physical_gate_counters"].update(after=None),
                     lambda s: s.accounting["physical_gate_counters"]["after"].update(errors=-1),
                     lambda s: s.accounting.update(logical_model_queries=1),
                     lambda s: s.accounting.update(provider_responses_recorded=True),
                     lambda s: s.accounting.update(cost_known=False),
                     lambda s: s.accounting["pilot_dispatch_counters"].update(reservations=1),
                     lambda s: s.events.append({"event": "reservation"})]
        for index, mutate in enumerate(mutations):
            def accounting(state, pricing):
                snapshot(state, pricing)
                mutate(state)
            with self.subTest(index=index), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with first_import_block(root), patch.object(review, "_accounting_snapshot", accounting):
                    row = review.review_one(root, "seed", "a" * 40, "image", root, None)
            self.assertTrue(row["campaign_stop_required"])
            self.assertEqual(row["failure_code"], "accounting_failure")

    def test_final_candidate_gate_still_rejects_test_process_network_and_mutation_helpers(self):
        prefixes = ("import pytest", "import unittest", "import subprocess", "import socket",
                    "import pathlib\npathlib.Path('/tmp/x').write_text('x')",
                    "import os\nos.chmod('/testbed/source.py', 0o777)")
        for prefix in prefixes:
            script = prefix + "\n" + candidate()["script"]
            with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                review.validate_script(script)
        self.assertFalse(review.structural_gate(candidate(), [replay(), replay("two", script_unchanged=False)])["structural_gate_passed"])


if __name__ == "__main__":
    unittest.main()
