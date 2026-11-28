"""Source-focused offline regressions for review rejection and infrastructure failures."""
from contextlib import contextmanager, ExitStack, nullcontext
from copy import deepcopy
import builtins
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import metrics, pilot, pilot_review as review, pilot_runtime as runtime
from . import pilot_tests as helpers
from .pilot_tests import candidate, replay, native_exceptions


SENTINEL = "PRIVATE_PROVIDER_TEXT_DO_NOT_PERSIST"


@contextmanager
def fake_review(root, *, fault=None, reject=None, exhausted=False, clock_events=(), loop_runner=None):
    """Replace external boundaries, not review_one/execute or their finalizers."""
    state = SimpleNamespace(boxes=[], agents=[], models=[], reads=0, task=0)
    context = [{"role": "system", "content": "system"}, {"role": "user", "content": "task"}]

    def fail(stage):
        if fault == stage:
            raise RuntimeError(SENTINEL)

    class Box:
        def __init__(self, *_):
            self.number = len(state.boxes)
            self.checks, self.health_fault = [], False
            state.boxes.append(self)
        def __enter__(self):
            self.checks.append({"kind": "enter", "box": self.number})
            self.checks.append({"kind": "container_mount_check", "returncode": 0,
                                "exception_info": None, "output": "[]"})
            fail("review_enter" if self.number == 0 else "replay_enter")
            if self.number == 2:
                fail("second_replay_enter")
            return self
        def __exit__(self, *_):
            self.checks.append({"kind": "cleanup", "box": self.number, "cleanup_succeeded": True,
                                "returncode": 0, "exception_info": None})
        def model_wait(self):
            return nullcontext()
        def citation(self, _):
            self.checks.append({"kind": "citation", "box": self.number})
            fail("citation")
            if self.number == 2:
                fail("second_citation")
            return {"evidence_found": reject != state.task,
                    "reason_code": "citation_evidence_mismatch"}
        def replay(self, _):
            self.checks.append({"kind": "replay", "box": self.number})
            fail("replay")
            if self.number == 2:
                fail("second_replay")
            return replay(str(self.number))

    class Agent:
        def __init__(self, *_a, **_k):
            self.n_calls, self.messages = 0, []
            state.agents.append(self)
        def serialize(self):
            fail("serialize")
            return {"messages": self.messages, "info": {}}

    def model(**_):
        value = SimpleNamespace()
        state.models.append(value)
        return value

    def loop(agent, _box):
        state.task += 1
        agent.n_calls = pilot.POLICY["max_queries_per_seed"] if exhausted else 2
        agent.messages.extend({"role": "assistant", "content": "offline response"}
                              for _ in range(agent.n_calls))
        # SDK reservations are intentionally not equal to logical queries.
        events = ["reservation", "error", "reservation", "response", "reservation", "response"]
        if state.task == 1:
            events = events[2:]  # 26 own SDK reservations across nine tasks, not 26 queries.
        state.models[-1]._pilot_dispatch_events.extend({"event": e} for e in events)
        state.models[-1]._pilot_clock_events.extend(deepcopy(clock_events))
        if fault == "clock_error":
            quota = review.trusted_import("quota", pilot.BASE / "quota.py")
            raise quota.ClockError({"private": SENTINEL})
        if fault in ("metrics_unknown", "dispatch_unknown"):
            if fault == "metrics_unknown":
                agent.n_calls = None
            else:
                state.models[-1]._pilot_dispatch_events.append(None)
            raise RuntimeError(SENTINEL)
        fail("loop")
        if loop_runner is not None:
            agent.n_calls = 0
            return loop_runner(agent, _box)
        value = ({"decision": "none", "stop_reason": "task_query_budget_exhausted"} if exhausted else
                 dict(candidate(), stop_reason="candidate_submitted", submission_query_index=2))
        return value, SimpleNamespace(errors=[])

    def counts(_):
        state.reads += 1
        fail("ledger_after" if state.reads % 2 == 0 else "ledger_before")
        return {"reservations": 100 + state.reads * 4,
                "responses": 90 + state.reads * 3, "errors": 10 + state.reads}

    def read(path):
        if path.name == "review-context.json":
            return deepcopy(context)
        if path.name == "native-config.json":
            return {"model": {"model_kwargs": {}}, "agent": {}}
        return {"instances": [{"instance_id": f"django__django-{i}", "base_commit": "a" * 40}
                              for i in range(9)]}

    with ExitStack() as stack:
        for target, name, replacement in (
            (runtime, "host", unittest.mock.Mock(side_effect=AssertionError("no Docker"))),
            (runtime, "Sandbox", Box), (runtime, "quota_gate", lambda: object()),
            (review, "runtime_imports", lambda _: (Agent, model)),
            (review, "load_bundle", lambda _: ({"artifacts": {}}, [])), (review, "read_regular", lambda _: b"A"),
            (review, "read_json", read), (runtime, "read_json", read),
            (review, "review_loop", loop), (review, "ledger_counts", counts)):
            stack.enter_context(patch.object(target, name, replacement))
        yield state


class TerminalAndEvidenceTests(unittest.TestCase):
    def test_raw_json_is_exact_and_never_shell_tokenized(self):
        value = candidate()
        value["explanation"] = "can't strip 'apostrophes', \"quotes\", C:\\src\\file or π"
        value["script"] = "import example\nvalue = example.result(\"can't\\\\x\")\nassert value == 3, 'PILOT_ASSERTION_V1'\n"
        raw = json.dumps(value, ensure_ascii=False, indent=2)
        with native_exceptions() as kinds, patch.object(runtime, "host") as host, \
             patch.object(runtime.shlex, "split", side_effect=AssertionError("raw JSON used shlex")):
            box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"A")
            with self.assertRaises(kinds.Submitted) as caught:
                box.execute({"command": pilot.REVIEW_COMMAND + "\n" + raw})
            extra = caught.exception.messages[0]["extra"]
            self.assertEqual(extra["submission"], raw)
            self.assertEqual(review.parse_candidate(extra), value)
            self.assertEqual(box.commands, 0)
            host.assert_not_called()

    def test_malformed_raw_json_is_recoverable_not_shell(self):
        payloads = ('{"decision":', '{"decision":"abstain"}; true', '[{}]',
                    '{"decision":"abstain","reason":"x"}\n| anything', '{"bad":"\\q"}')
        with native_exceptions() as kinds, patch.object(runtime, "host") as host:
            for raw in payloads:
                with self.subTest(raw=raw):
                    box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"A")
                    result = box.execute({"command": pilot.REVIEW_COMMAND + "\n" + raw})
                    self.assertEqual(result["reason_code"], "invalid_submission")
                    self.assertEqual(box.invalid_submission_attempts, 1)
                    self.assertEqual(box.commands, 0)
            host.assert_not_called()

    def test_nul_citation_evidence_is_invalid_submission_and_never_calls_host(self):
        value = candidate()
        value["citation"]["evidence"] += "\x00"
        with self.assertRaisesRegex(ValueError, "citation/explanation invalid"):
            review.parse_candidate({"exit_status": "Submitted", "submission": json.dumps(value)})
        box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"A")
        with patch.object(runtime, "host") as host:
            observed = box.citation(value)
        self.assertFalse(observed["evidence_found"])
        self.assertEqual(observed["reason_code"], "citation_evidence_mismatch")
        host.assert_not_called()

    def test_citation_rejections_are_data_but_docker_fault_is_infrastructure(self):
        box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"A")
        for code in ("citation_path_missing", "citation_evidence_mismatch", "citation_line_range_invalid"):
            output = json.dumps({"reason_code": code, "evidence_found": False})
            with self.subTest(code=code), patch.object(runtime, "host", return_value={
                    "returncode": 0, "output": output, "exception_info": None, "reason_code": "fixture"}):
                observed = box.citation(candidate())
                self.assertFalse(observed["evidence_found"])
                self.assertEqual(observed["reason_code"], code)
        with patch.object(runtime, "host", return_value={
                "returncode": 125, "output": "Docker unavailable", "exception_info": None, "reason_code": "fixture"}):
            with self.assertRaises(ValueError):
                box.citation(candidate())

    def test_checker_really_reports_missing_and_stale_source(self):
        box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"A")
        matched = json.dumps({"reason_code": "citation_matched", "evidence_found": True})
        with patch.object(box, "fixed", return_value=matched) as fixed:
            box.citation(candidate())
        argv = fixed.call_args.args[0]
        program = argv[argv.index("-c") + 1]
        for exists, text, code in ((False, "", "citation_path_missing"),
                                   (True, "one\ntwo\nthree\nfour", "citation_evidence_mismatch"),
                                   (True, "one", "citation_line_range_invalid")):
            with self.subTest(code=code), patch.object(Path, "exists", return_value=exists), \
                 patch.object(Path, "is_file", return_value=True), patch.object(Path, "read_text", return_value=text), \
                 patch.object(sys, "argv", ["checker", "src/example.py", "2", "4", "public contract"]), \
                 patch.object(builtins, "print") as output:
                exec(program, {})
            self.assertEqual(json.loads(output.call_args.args[0]),
                             {"reason_code": code, "evidence_found": False})

    def test_gate_requires_explicit_true_citation_on_both_restores(self):
        for citation in (None, {}, {"evidence_found": False}, {"evidence_found": 1}):
            with self.subTest(citation=citation):
                rows = [replay(), replay("two", citation_check=citation)]
                self.assertFalse(review.structural_gate(candidate(), rows)["structural_gate_passed"])
        missing = replay("two")
        del missing["citation_check"]
        self.assertFalse(review.structural_gate(candidate(), [replay(), missing])["structural_gate_passed"])

    def test_finalization_queries_receive_remaining_budget_reminders(self):
        agent, (value, _) = helpers.CorrectionTests().run_loop(pilot.POLICY["max_queries_per_seed"], mode="prose")
        notices = [m["content"] for m in agent.messages if m["role"] == "user" and
                   m["content"].startswith("Review finalization:")]
        slots = pilot.POLICY["finalization_queries"]
        self.assertEqual(len(notices), slots)
        for remaining, text in zip(range(slots, 0, -1), notices):
            self.assertIn(f"{remaining} logical queries remaining", text)
            self.assertIn("pilot-submit-review\n{RAW JSON}", text)
            self.assertIn("unused-query transfer", text)
        self.assertIn("No further sandbox inspection", notices[-1])
        self.assertEqual(value["stop_reason"], "task_query_budget_exhausted")


class ReviewFailureTests(unittest.TestCase):
    def clock_event(self, *, failure=False):
        return dict(event="clock_error" if failure else "clock_recovered", operation="outcome",
                    reason_code="clock_recovery_timeout" if failure else "clock_caught_up",
                    wall_delta_seconds=-2.0, monotonic_wait_seconds=2.0,
                    recovery_timeout_seconds=2.0, query_index=1, attempt_number=2, reservation=7)

    def test_clock_failure_checkpoint_and_artifact_have_only_safe_diagnostics(self):
        safe = self.clock_event(failure=True)
        untrusted = dict(safe, prompt=SENTINEL, response=SENTINEL, traceback=SENTINEL)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with fake_review(root, fault="clock_error", clock_events=[untrusted]):
                result = review.review_one(root, "seed", "a" * 40, "image", root, None)
            checkpoint = json.loads((root / "seed/failure-checkpoint.json").read_text())
            events = json.loads((root / "seed/clock-events.json").read_text())
            self.assertEqual(events, [safe])
            self.assertEqual(checkpoint["quota_clock_error"], safe)
            self.assertEqual(result["quota_clock_error"], safe)
            self.assertEqual(result["runtime_error"], "ClockError")
            self.assertEqual(result["failure_stage"], "review_loop")
            self.assertTrue(result["campaign_stop_required"])
            summary = result["accounting"]["quota_clock_summary"]
            self.assertEqual((summary["recoveries"], summary["errors"], summary["telemetry_complete"]),
                             (0, 1, True))
            self.assertNotIn(SENTINEL, "".join(p.read_text() for p in (root / "seed").iterdir()))

    def test_clock_recovery_counts_are_known_but_malformed_telemetry_is_unknown(self):
        safe = self.clock_event()
        malformed = [None, {"event": SENTINEL}, dict(safe, query_index=True),
                     dict(safe, monotonic_wait_seconds=float("inf")),
                     dict(safe, reason_code=SENTINEL)]
        for invalid in [[], *[[row] for row in malformed], malformed]:
            with self.subTest(invalid=invalid), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with fake_review(root, clock_events=[dict(safe, private=SENTINEL), *invalid]):
                    result = review.review_one(root, "seed", "a" * 40, "image", root, None)
                self.assertIs(result["campaign_stop_required"], bool(invalid))
                self.assertIsNone(result["quota_clock_error"])
                self.assertEqual(json.loads((root / "seed/clock-events.json").read_text()), [safe])
                summary = result["accounting"]["quota_clock_summary"]
                self.assertIs(summary["telemetry_complete"], not bool(invalid))
                self.assertEqual(summary["recoveries"], None if invalid else 1)
                self.assertEqual(summary["errors"], None if invalid else 0)
                self.assertNotIn(SENTINEL, "".join(p.read_text() for p in (root / "seed").iterdir()))

    def test_exception_exit_uses_fixed_safe_label_not_provider_text_or_class(self):
        messages = []
        agent = SimpleNamespace(add_messages=lambda *items: messages.extend(items))
        for error, label in ((RuntimeError(SENTINEL), "RuntimeError"),
                             (type(SENTINEL, (Exception,), {})(SENTINEL), "OtherError")):
            with self.subTest(label=label):
                review.record_sanitized_exception(agent, error)
                self.assertEqual(messages[-1], {"role": "exit", "content": label,
                    "extra": {"exit_status": label, "submission": "", "exception_redacted": True}})
        self.assertNotIn(SENTINEL, json.dumps(messages))

    def test_checks_survive_enter_citation_and_replay_exceptions_exactly_once(self):
        stages = {"review_enter": "review_sandbox_enter", "replay_enter": "replay_sandbox_enter",
                  "citation": "replay_citation", "replay": "replay_execution",
                  "second_replay_enter": "replay_sandbox_enter",
                  "second_citation": "replay_citation", "second_replay": "replay_execution"}
        for fault, stage in stages.items():
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with fake_review(root, fault=fault) as state:
                    result = review.review_one(root, "seed", "a" * 40, "image", root, None)
                checks = json.loads((root / "seed/checks.json").read_text())
                expected = [dict(check, source_stage="review" if i == 0 else "replay",
                                 replay_index=None if i == 0 else i)
                            for i, box in enumerate(state.boxes) for check in box.checks]
                self.assertEqual(checks, expected)
                self.assertEqual(result["failure_stage"], stage)
                index = 2 if fault.startswith("second_") else 1
                self.assertEqual(result["failure_replay_index"], None if fault == "review_enter" else index)
                self.assertTrue(result["campaign_stop_required"])
                self.assertEqual(result["runtime_error"], "RuntimeError")
                self.assertNotIn(SENTINEL, "".join(p.read_text() for p in (root / "seed").iterdir()))
                if fault != "review_enter":
                    self.assertEqual(result["replays"][index - 1]["failure_stage"], stage)
                if fault in ("replay", "second_replay"):
                    self.assertTrue(result["replays"][index - 1]["citation_check"]["evidence_found"])

    def test_cleanup_failure_never_masks_original_even_before_enter_returns(self):
        for cleanup in (RuntimeError(SENTINEL), {"returncode": 1, "exception_info": None, "reason_code": "fixture", "output": "failed"}):
            box = runtime.Sandbox("sha256:" + "a" * 64, "a" * 40, b"A")
            original = ValueError("original setup error")
            replies = [{"returncode": 0, "output": "container", "exception_info": None, "reason_code": "fixture"},
                       {"returncode": 0, "output": "[]", "exception_info": None, "reason_code": "fixture"}, cleanup]
            with self.subTest(cleanup=cleanup), patch.object(runtime, "host", side_effect=replies), \
                 patch.object(box, "setup", side_effect=original):
                with self.assertRaises(ValueError) as caught:
                    with box:
                        self.fail("setup should not return")
                self.assertIs(caught.exception, original)
            self.assertEqual(box.checks[-1]["kind"], "cleanup")
            self.assertFalse(box.checks[-1]["cleanup_succeeded"])
        with patch.object(runtime, "host", side_effect=RuntimeError(SENTINEL)):
            with self.assertRaisesRegex(RuntimeError, "^sandbox containment failed$"):
                box.__exit__(None, None, None)

    def test_metrics_failure_has_checkpoint_unknown_accounting_and_safe_diagnostics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def broken_metrics(*_a, **_k):
                for name in ("checks.json", "candidate.json", "replays.json", "failure-checkpoint.json"):
                    self.assertTrue((root / "seed" / name).is_file(), name)
                raise type(SENTINEL, (Exception,), {})(SENTINEL)
            with fake_review(root), patch.object(metrics, "phase_metrics", side_effect=broken_metrics):
                result = review.review_one(root, "seed", "a" * 40, "image", root, None)
            self.assertEqual(result["failure_stage"], "phase_metrics")
            self.assertEqual(result["accounting_error"], "OtherError")
            self.assertTrue(result["campaign_stop_required"])
            accounting = result["accounting"]
            self.assertFalse(accounting["cost_known"])
            self.assertFalse(accounting["response_accounting_complete"])
            self.assertIsNone(accounting["cost_usd"])
            self.assertTrue(all(value is None for value in accounting["usage"].values()))
            self.assertNotIn(SENTINEL, "".join(p.read_text() for p in (root / "seed").iterdir()))

    def test_finalization_faults_preserve_primary_stage_and_unknown_ledger(self):
        for fault, stage in (("ledger_before", "ledger_before"), ("ledger_after", "ledger_after"),
                             ("serialize", "trajectory_serialization")):
            with self.subTest(fault=fault), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                with fake_review(root, fault=fault):
                    result = review.review_one(root, "seed", "a" * 40, "image", root, None)
                self.assertEqual(result["failure_stage"], stage)
                self.assertTrue(result["campaign_stop_required"])
                if fault.startswith("ledger"):
                    self.assertEqual(result["accounting_error"], "RuntimeError")
                    self.assertIsNone(result["accounting"]["physical_gate_counters"]["delta"])


class CampaignTests(unittest.TestCase):
    def campaign(self, root, *, reject=None, exhausted=False, infrastructure=False,
                 fault=None, mutate_result=None, loop_runner=None):
        bundle, output = root / "bundle", root / "output"
        bundle.mkdir()
        rows = [{"eligible": True, "instance_id": f"django__django-{i}"} for i in range(9)]
        report = {"blockers": [], "images": {r["instance_id"]: "image" for r in rows},
                  "pricing": None, "shared_quota": {"allowance": 450, "reservations_last_known": 100}}
        args = SimpleNamespace(bundle=bundle, execution_output=output)
        original = review.review_one
        def one(*args):
            if infrastructure and len(state.agents) == 2:
                if infrastructure == "ledger_after":
                    counts = {"reservations": 120, "responses": 110, "errors": 10}
                    with patch.object(review, "ledger_counts", side_effect=[counts, RuntimeError(SENTINEL)]):
                        return original(*args)
                with patch.object(review, "review_loop", side_effect=RuntimeError(SENTINEL)):
                    return original(*args)
            value = original(*args)
            if mutate_result is not None:
                mutate_result(value)
            return value
        metrics_fault = (patch.object(metrics, "phase_metrics", side_effect=
                         type(SENTINEL, (Exception,), {})(SENTINEL))
                         if fault == "metrics_unknown" else nullcontext())
        with fake_review(root, reject=reject, exhausted=exhausted, fault=fault, loop_runner=loop_runner) as state, \
             metrics_fault, \
             patch.object(runtime, "runtime_path", side_effect=lambda p: p), \
             patch.object(runtime, "load_bundle", return_value=({"eligible_count": 9}, rows)), \
             patch.object(review, "review_one", side_effect=one):
            result = runtime.execute(args, report)
        self.assertEqual(json.loads((output / "results.json").read_text()), result)
        return result

    def assert_budget(self, result, tasks, used, termination):
        budget = result["campaign_budget"]
        self.assertEqual(budget["logical_query_limit"], pilot.POLICY["max_logical_queries"])
        self.assertEqual(budget["task_query_limit"], pilot.POLICY["max_queries_per_seed"])
        self.assertEqual(budget["logical_queries_used"], used)
        self.assertEqual(budget["logical_queries_remaining"], pilot.POLICY["max_logical_queries"] - used)
        self.assertEqual(budget["tasks_planned"], 9)
        self.assertEqual(budget["tasks_processed"], tasks)
        self.assertEqual(budget["tasks_remaining"], 9 - tasks)
        self.assertEqual(budget["termination_reason"], termination)
        self.assertEqual(result["termination_reason"], termination)
        for task in result["results"]:
            task_budget = task["task_budget_summary"]
            queries = task["accounting"]["logical_model_queries"]
            self.assertEqual(task_budget["logical_queries_used"], queries)
            self.assertEqual(task_budget["logical_queries_remaining"], pilot.POLICY["max_queries_per_seed"] - queries)
            self.assertEqual(task_budget["logical_query_limit"], pilot.POLICY["max_queries_per_seed"])
            self.assertEqual(task_budget["termination_scope"], "task")
            self.assertFalse(task_budget["unspent_queries_transferable"])
            self.assertEqual(task_budget, task["accounting"]["task_budget_summary"])

    def test_task_three_rejected_all_six_remaining_tasks_still_execute(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.campaign(Path(directory), reject=3)
        self.assert_budget(result, 9, 18, "completed_all_eligible")
        rejected = result["results"][2]
        self.assertEqual(rejected["stop_reason"], "candidate_rejected")
        self.assertEqual(rejected["rejection_reason"], "citation_evidence_not_found")
        self.assertFalse(rejected["campaign_stop_required"])
        self.assertIsNone(rejected["runtime_error"])
        self.assertEqual(len(rejected["replays"]), 1)
        self.assertEqual(rejected["replays"][0]["replay_status"], "not_run")
        budget = result["campaign_budget"]
        self.assertEqual(budget["pilot_dispatch_counters"], {"reservations": 26, "responses": 18, "errors": 8})
        self.assertEqual(budget["shared_quota"]["reservations_last_known"], 172)
        self.assertEqual(budget["shared_quota"]["remaining_last_known"], 278)
        for index, task in enumerate(result["results"]):
            accounting = task["accounting"]
            self.assertEqual(accounting["pilot_dispatch_counters"]["reservations"], 2 if index == 0 else 3)
            self.assertEqual(accounting["physical_gate_counters"]["delta"]["reservations"], 4)
        self.assertIsNone(result["actual_cost_usd"])

    def test_genuine_infrastructure_failure_stops_at_task_three(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.campaign(Path(directory), infrastructure=True)
        self.assert_budget(result, 3, 4, "RuntimeError")
        self.assertTrue(result["results"][-1]["campaign_stop_required"])
        self.assertEqual(result["results"][-1]["failure_stage"], "review_loop")

    def test_ledger_after_failure_still_writes_stopped_campaign_report(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.campaign(Path(directory), infrastructure="ledger_after")
        self.assert_budget(result, 3, 6, "RuntimeError")
        self.assertEqual(result["results"][-1]["failure_stage"], "ledger_after")
        self.assertTrue(result["results"][-1]["campaign_stop_required"])

    def test_unknown_metrics_stops_after_one_task_and_persists_original_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = self.campaign(root, fault="metrics_unknown")
            task = result["results"][0]
            persisted = json.loads((root / "output" / task["instance_id"] / "result.json").read_text())
            self.assertEqual(persisted, task)
            self.assertNotIn(SENTINEL, json.dumps(result))
        budget = result["campaign_budget"]
        self.assertEqual(result["termination_reason"], "accounting_error")
        self.assertEqual(budget["termination_reason"], "accounting_error")
        self.assertEqual((budget["tasks_planned"], budget["tasks_processed"], budget["tasks_remaining"]), (9, 1, 8))
        self.assertEqual(len(result["results"]), 1)
        self.assertIsNone(budget["logical_queries_used"])
        self.assertIsNone(budget["logical_queries_remaining"])
        self.assertIsNone(task["accounting"]["logical_model_queries"])
        self.assertIsNone(task["task_budget_summary"]["logical_queries_used"])
        self.assertIsNone(task["task_budget_summary"]["logical_queries_remaining"])
        self.assertFalse(task["accounting"]["cost_known"])
        self.assertIsNone(result["actual_usage_priced_cost_usd"])
        self.assertEqual(task["runtime_error"], "RuntimeError")
        self.assertEqual(task["failure_stage"], "review_loop")
        self.assertEqual(task["accounting_error"], "OtherError")
        self.assertEqual(task["accounting"]["accounting_error"], "OtherError")
        self.assertTrue(task["campaign_stop_required"])

    def test_unknown_dispatch_stops_after_one_task_and_preserves_unknown_counts(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.campaign(Path(directory), fault="dispatch_unknown")
        self.assert_budget(result, 1, 2, "RuntimeError")
        self.assertEqual(len(result["results"]), 1)
        task = result["results"][0]
        self.assertEqual(task["runtime_error"], "RuntimeError")
        self.assertEqual(task["failure_stage"], "review_loop")
        self.assertEqual(task["accounting_error"], "OtherError")
        self.assertEqual(task["accounting"]["accounting_error"], "OtherError")
        self.assertTrue(task["campaign_stop_required"])
        unknown = {key: None for key in ("reservations", "responses", "errors")}
        self.assertEqual(task["accounting"]["pilot_dispatch_counters"], unknown)
        self.assertEqual(result["campaign_budget"]["pilot_dispatch_counters"], unknown)
        self.assertNotIn(SENTINEL, json.dumps(result))

    def test_one_unknown_dispatch_count_and_last_shared_snapshot_stay_unknown(self):
        def unknown_last(task):
            if task["instance_id"] == "django__django-8":
                task["accounting"]["pilot_dispatch_counters"]["reservations"] = None
                task["accounting"]["physical_gate_counters"]["after"] = None
        with tempfile.TemporaryDirectory() as directory:
            result = self.campaign(Path(directory), mutate_result=unknown_last)
        self.assert_budget(result, 9, 18, "completed_all_eligible")
        budget = result["campaign_budget"]
        self.assertEqual(budget["pilot_dispatch_counters"],
                         {"reservations": None, "responses": 18, "errors": 8})
        self.assertIsNone(budget["shared_quota"]["reservations_last_known"])
        self.assertIsNone(budget["shared_quota"]["remaining_last_known"])

    def test_django_task_budget_exhaustion_does_not_stop_campaign(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.campaign(Path(directory), exhausted=True)
        limit = pilot.POLICY["max_queries_per_seed"]
        slots = pilot.POLICY["finalization_queries"]
        self.assert_budget(result, 9, 9 * limit, "completed_all_eligible")
        self.assertEqual(result["campaign_budget"]["inspection_phase_queries"], 9 * (limit - slots))
        self.assertEqual(result["campaign_budget"]["submission_only_phase_queries"], 9 * slots)
        self.assertEqual(result["terminal_counts"]["query_budget_exhausted"], 9)
        for task in result["results"]:
            self.assertEqual(task["task_budget_summary"]["finalization_slots"], slots)
            self.assertEqual(task["unsubmitted_probe_status"], "not_assessed")
            self.assertEqual(task["stop_reason"], "task_query_budget_exhausted")
            self.assertFalse(task["campaign_stop_required"])
            self.assertEqual(task["replays"], [])


@contextmanager
def terminal_failure_review(root, *, mutate=None, error="ServiceUnavailableError",
                            _fake=fake_review, **kwargs):
    """Emit FreeTierModel's durable fields, including two final-query failures."""
    with _fake(root, **kwargs) as state:
        normal_loop = review.review_loop
        def loop(agent, box):
            if state.task:
                return normal_loop(agent, box)
            state.task += 1
            agent.n_calls = 2
            agent.messages.append({"role": "assistant", "content": "first response"})
            events = []
            for query, attempt, reservation, label in (
                    (1, 1, 101, "response"), (2, 1, 102, "error"), (2, 2, 103, "error")):
                identity = dict(query_index=query, attempt_number=attempt, reservation=reservation)
                events.append(dict(identity, event="reservation"))
                outcome = dict(identity, event=label)
                if label == "error":
                    outcome.update(error_type=error, retry_after_seconds=None)
                events.append(outcome)
            if mutate is not None:
                mutate(events)
            state.models[-1]._pilot_dispatch_events[:] = events
            return ({"decision": "none", "stop_reason": "runtime_error"},
                    SimpleNamespace(errors=[SimpleNamespace(kind=error)]))
        def counts(_):
            state.reads += 1
            return dict(reservations=100 + (state.reads - 1) * 8,
                        responses=90 + (state.reads - 1) * 3, errors=10 + (state.reads - 1) * 5)
        with patch.object(review, "review_loop", loop), patch.object(review, "ledger_counts", counts):
            yield state


class TerminalProviderAccountingTests(unittest.TestCase):
    def run_failure(self, *, mutate=None, error="ServiceUnavailableError", accounting_mutate=None):
        snapshot = review._accounting_snapshot
        def accounting(state, pricing):
            snapshot(state, pricing)
            if accounting_mutate is not None:
                accounting_mutate(state.accounting)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with terminal_failure_review(root, mutate=mutate, error=error), \
                 patch.object(review, "_accounting_snapshot", accounting):
                result = review.review_one(root, "seed", "a" * 40, "image", root, None)
            self.assertEqual(json.loads((root / "seed/result.json").read_text()), result)
            return result

    def test_terminal_failed_query_is_accounted_without_response_or_known_cost(self):
        for error in review._TRANSIENT_ERRORS:
            with self.subTest(error=error):
                result = self.run_failure(error=error)
                self.assertEqual(result["failure_scope"], "task")
                self.assertEqual(result["failure_code"], "provider_transient_exhausted")
                self.assertFalse(result["campaign_stop_required"])
                accounting = result["accounting"]
                self.assertEqual(accounting["logical_model_queries"], 2)
                self.assertEqual(accounting["provider_responses_recorded"], 1)
                self.assertFalse(accounting["response_accounting_complete"])
                self.assertFalse(accounting["cost_known"])
                for key in ("cost_usd", "actual_usage_priced_cost_usd", "billing_cost_usd"):
                    self.assertIsNone(accounting[key])
                self.assertTrue(all(value is None for value in accounting["usage"].values()))

    def test_missing_unbalanced_misordered_or_unsafe_events_fail_closed(self):
        mutations = [lambda e: e.pop(), lambda e: e.pop(3),
                     lambda e: e.reverse(), lambda e: e[3].update(reservation=101),
                     lambda e: e[2].update(query_index=3),
                     lambda e: e[2].update(attempt_number=2),
                     lambda e: e[4].update(reservation=102),
                     lambda e: e[1].update(event="error", error_type="Timeout"),
                     lambda e: e[3].update(event="response"),
                     lambda e: e[3].update(error_type="OtherError"),
                     lambda e: e[3].update(error_type="AuthenticationError"),
                     lambda e: e[3].update(error_type="RateLimitError"),
                     lambda e: e[5].update(error_type="Timeout"),
                     lambda e: e[3].pop("attempt_number"), lambda e: e.clear()]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                result = self.run_failure(mutate=mutate)
                self.assertTrue(result["campaign_stop_required"])
                self.assertEqual(result["failure_code"], "accounting_failure")

    def test_invalid_ledger_or_response_counts_cannot_authorize_task_failure(self):
        mutations = [lambda a: a["physical_gate_counters"].update(after=None),
                     lambda a: a["physical_gate_counters"]["after"].update(reservations=99),
                     lambda a: a["physical_gate_counters"]["after"].update(errors=11),
                     lambda a: a["physical_gate_counters"]["before"].update(responses=True),
                     lambda a: a.update(provider_responses_recorded=0),
                     lambda a: a.update(response_accounting_complete=True),
                     lambda a: a.update(logical_model_queries=3)]
        for index, mutate in enumerate(mutations):
            with self.subTest(index=index):
                result = self.run_failure(accounting_mutate=mutate)
                self.assertTrue(result["campaign_stop_required"])
                self.assertEqual(result["failure_code"], "accounting_failure")

    def test_auth_quota_and_clock_failures_remain_campaign_fatal(self):
        for error in ("AuthenticationError", "RateLimitError", "QuotaExceeded", "ClockError"):
            with self.subTest(error=error):
                self.assertTrue(self.run_failure(error=error)["campaign_stop_required"])

    def test_subsequent_campaign_tasks_run_but_missing_outcome_stops_campaign(self):
        for mutate, expected in ((None, 9), (lambda events: events.pop(), 1)):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory:
                def fixture(root, **kwargs):
                    return terminal_failure_review(root, mutate=mutate, **kwargs)
                with patch.object(sys.modules[__name__], "fake_review", fixture):
                    result = CampaignTests().campaign(Path(directory))
                self.assertEqual(len(result["results"]), expected)
                self.assertIsNone(result["actual_usage_priced_cost_usd"])
                self.assertEqual(result["results"][0]["failure_scope"],
                                 "task" if expected == 9 else "campaign")


if __name__ == "__main__":
    unittest.main()
