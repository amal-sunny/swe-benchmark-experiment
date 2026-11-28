"""Synthetic, offline planner tests; never import the preserved runtime or Mini."""
import ast
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import copy
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("replication_planner", REPO / "tools/plan_replication.py")
planner = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(planner)


class ReplicationPlanTests(unittest.TestCase):
    def build(self, workspace="/srv/synthetic-replication", **kwargs):
        return planner.build_plan(REPO, workspace, **kwargs)

    def test_deterministic_static_plan_and_no_execution(self):
        with ExitStack() as stack:
            for name in ("subprocess.run", "subprocess.Popen", "os.system", "socket.socket",
                         "urllib.request.urlopen"):
                stack.enter_context(patch(name, side_effect=AssertionError("external operation")))
            first = self.build()
            self.assertEqual(first, self.build())
        self.assertEqual(first["mode"], "plan_only")
        self.assertIs(first["executed"], False)
        tree = ast.parse((REPO / "tools/plan_replication.py").read_text())
        imports = {n.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for n in node.names}
        self.assertFalse(imports & {"subprocess", "os", "socket", "requests", "minisweagent", "baseline"})
        # Python strings containing future commands must not become executable planner calls.
        calls = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertFalse(calls & {"eval", "exec", "__import__"})
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            planner.main(["--workspace", first["workspace"], "--execute"])
        self.assertEqual(error.exception.code, 2)

    def test_five_explicit_disjoint_shards_per_generation(self):
        plan = self.build()
        for group in ("default", "high"):
            commands = [s for s in plan["steps"] if s.get("group") == group]
            self.assertEqual([s["shard"] for s in commands], list("abcde"))
            self.assertEqual([len(s["instance_ids"]) for s in commands], [2] * 5)
            self.assertEqual(len({i for s in commands for i in s["instance_ids"]}), 10)
            for step in commands:
                self.assertIn(f"/runs/{step['shard']}-{group}", " ".join(x for x in step["argv"] if isinstance(x, str)))
        high = [s for s in plan["steps"] if s.get("group") == "high"]
        for step in high:
            argv = step["argv"]
            first = argv.index("-c")
            self.assertTrue(argv[first + 1].endswith("complete.yaml"))
            self.assertEqual(argv[first + 2:first + 6], ["-c", "agent.step_limit=100", "-c", "model.model_kwargs.reasoning_effort=high"])
            self.assertEqual(argv[argv.index("--model-class") + 1], "free_tier_model.FreeTierModel")
            self.assertEqual(step["environment"]["PYTHONPATH"], plan["legacy_root"])

    def test_modes_do_not_rewrite_profile_or_claim_equivalence(self):
        plan = self.build(generation_mode="original-uncapped", high_output_tokens=8192)
        default = next(s for s in plan["steps"] if s["id"] == "default-a")
        high = next(s for s in plan["steps"] if s["id"] == "high-a")
        self.assertNotIn("--step-limit", default["argv"])
        self.assertIn("agent.step_limit=100", high["argv"])
        self.assertIn("model.model_kwargs.max_tokens=8192", high["argv"])
        self.assertIn("changed high output cap", plan["label"])
        for bad in (0, 65537, True):
            with self.assertRaises(ValueError):
                self.build(high_output_tokens=bad)
        profile = json.loads((REPO / planner.LEGACY / "profile.json").read_text())
        self.assertEqual(profile["agent"]["step_limit"], 0)
        self.assertNotIn("reasoning_effort", profile["model"]["model_kwargs"])

    def test_fresh_manifest_bridge_exports_and_grade_composition(self):
        plan = self.build()
        steps = {s["id"]: s for s in plan["steps"]}
        for group in ("default", "high"):
            export = steps[f"{group}-export"]["argv"]
            maps = [x for x in export if x.endswith("/preds.json")]
            self.assertEqual(len(maps), 5)
            self.assertEqual(len(set(maps)), 5)
            prepare = steps[f"{group}-eval-prepare"]["argv"]
            self.assertEqual(prepare[prepare.index("--run-group") + 1], group)
            self.assertNotIn("--preds", prepare)  # evaluator accepts group layout, not invented flags
            self.assertIn("--download-dataset", prepare)
        bridge = steps["review-prepare"]["argv"]
        self.assertTrue(bridge[-1].endswith("/runs/eval-default/manifest.json"))
        self.assertIn("manifest=sys.argv[3]", bridge[4])
        self.assertNotIn("--manifest", bridge)
        self.assertIn("/runs/eval-default/dataset.jsonl", " ".join(steps["changed-prepare"]["argv"]))
        report = steps["changed-report"]["argv"]
        self.assertTrue(report[-1].endswith("/runs/eval-default"))
        self.assertNotIn("runs/eval-001", json.dumps(plan))
        for stage in ("default-a", "high-a", "review-execute", "repair-execute"):
            self.assertNotIn("dataset.jsonl", steps[stage]["shell"])
        for stage in ("review", "repair"):
            self.assertLess(list(steps).index(stage + "-prepare"), list(steps).index(stage + "-plan"))
            self.assertLess(list(steps).index(stage + "-plan"), list(steps).index(stage + "-execute"))

    def test_real_vcs_install_and_no_metadata_fabrication(self):
        steps = {s["id"]: s for s in self.build()["steps"]}
        self.assertEqual(steps["install-mini"]["argv"][-1], planner.MINI_VCS)
        self.assertIn("git+https://", planner.MINI_VCS)
        self.assertTrue(planner.MINI_VCS.endswith("@" + planner.MINI_COMMIT))
        self.assertNotIn("implementation/mini-swe-agent", steps["install-mini"]["shell"])
        self.assertIn("read_text('direct_url.json')", planner.VERIFY_MINI)
        self.assertNotIn("write", planner.VERIFY_MINI)
        self.assertIn("vcs_info", planner.VERIFY_MINI)
        self.assertIn("baseline.py", steps["configure"]["shell"])
        self.assertEqual(steps["high-a"]["environment"]["MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT"], "1")
        for name in planner.RUNTIME_QUOTA:
            self.assertNotIn(name, steps["high-a"]["environment"])

    def test_shell_arguments_are_quoted_and_runtime_refs_are_not_user_code(self):
        workspace = "/srv/synthetic space/quote'$(touch BAD);#"
        plan = self.build(workspace)
        for step in plan["steps"]:
            # Replace only approved runtime placeholders with inert tokens for shell parsing.
            rendered = step["shell"]
            def literal(value):
                return "runtime-" + value["env"] if isinstance(value, dict) else value
            for name in planner.RUNTIME_QUOTA:
                rendered = rendered.replace(planner.shell_token({"env": name}), "runtime-" + name)
            prefix = ["env", *[x for name in step["unset_environment"] for x in ("-u", name)],
                      *[f"{k}={v}" for k, v in sorted(step["environment"].items())]]
            expected = ([*prefix, *map(literal, step["argv"])]
                        if step["environment"] or step["unset_environment"] else list(map(literal, step["argv"])))
            if step["quota_preflight_argv"]:
                expected = [*map(literal, step["quota_preflight_argv"]), "&&", *expected]
            self.assertEqual(shlex.split(rendered), expected)
        for bad in ("relative", "/", "/srv/../bad", "/srv//bad", "/srv/evil\ncommand", "/srv/x=y"):
            with self.assertRaises(ValueError):
                self.build(bad)
        with self.assertRaises(ValueError):
            planner.shell_token({"env": "GEMINI_API_KEY"})
        with self.assertRaises(ValueError):
            self.build(str(REPO / "evidence/new-workspace"))

    def test_output_exclusive_check_readonly_and_source_binding(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()  # macOS /var is a symlink to /private/var.
            output = root / "plan.json"
            flags = ["--source-root", str(REPO), "--workspace", "/srv/synthetic-replication"]
            self.assertEqual(planner.main([*flags, "--output", str(output)]), 0)
            original = output.read_bytes()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(planner.main([*flags, "--check", str(output)]), 0)
            self.assertEqual(original, output.read_bytes())
            for extra in (["--output", str(output)], ["--generation-mode", "original-uncapped", "--check", str(output)]):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    planner.main([*flags, *extra])
            self.assertEqual(original, output.read_bytes())
            # A synthetic altered source identity must fail; never rebase/overwrite the frozen plan.
            hashes, shards = planner.source_snapshot(REPO)
            changed = copy.deepcopy(hashes)
            changed["implementation/legacy/baseline.py"] = "0" * 64
            with patch.object(planner, "source_snapshot", return_value=(changed, shards)):
                with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                    planner.main([*flags, "--check", str(output)])
            self.assertEqual(original, output.read_bytes())

    @staticmethod
    def run_bridge(code, *args):
        # Execute only planner-authored stdlib snippets against synthetic fixtures,
        # never preserved experiment scripts, evidence, Mini, or a real quota ledger.
        with patch("sys.argv", ["synthetic-bridge", *map(str, args)]), redirect_stdout(io.StringIO()):
            exec(compile(code, "<synthetic-planner-bridge>", "exec"), {"__name__": "__main__"})

    @staticmethod
    def review_fixture(root, eligible=9, reason="ValueError: not pinned Submitted A"):
        rows = [{"instance_id": f"synthetic-{n}", "eligible": n < eligible,
                 "selected_attempt": 0, "reason": None if n < eligible else reason,
                 "runtime_verified": False} for n in range(10)]
        return ReplicationPlanTests.write_review_fixture(root, rows)

    @staticmethod
    def write_review_fixture(root, rows):
        raw = planner.encoded(rows).encode()
        (root / "cohort-status.json").write_bytes(raw)
        manifest = {"eligible_count": sum(r["eligible"] is True for r in rows), "cohort_count": len(rows),
                    "artifacts": {"cohort-status.json": {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}}}
        (root / "manifest.json").write_text(planner.encoded(manifest))
        return rows

    @staticmethod
    def source_fixture(root, interval=4):
        # Minimal AST-only source tree. None of these files are imported/executed.
        for name in {*planner.INSPECTED, *planner.CLI_FLAGS}:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("\n".join(f"parser.add_argument({flag!r})" for flag in sorted(planner.CLI_FLAGS.get(name, ()))))
        base = root / planner.LEGACY
        (base / "profile.json").write_text(planner.encoded({"mini": {"version": "2.4.6", "commit": planner.MINI_COMMIT},
                                                          "retry": {"min_interval_seconds": interval}}))
        shards = {s: [f"synthetic-{s}-0", f"synthetic-{s}-1"] for s in "abcde"}
        (base / "cohort.json").write_text(planner.encoded({"shards": shards,
            "instances": [{"instance_id": iid} for ids in shards.values() for iid in ids]}))

    def test_staged_environment_explicitly_unsets_generation_config(self):
        steps = {s["id"]: s for s in self.build()["steps"]}
        for name in ("default-a", "high-a", "configure"):
            self.assertTrue(steps[name]["environment"]["MSWEA_GLOBAL_CONFIG_DIR"].endswith("/.runtime/mini-config"))
            self.assertEqual(steps[name]["unset_environment"], [])
        for name, step in steps.items():
            if name.startswith(("review-", "repair-")):
                self.assertNotIn("MSWEA_GLOBAL_CONFIG_DIR", step["environment"])
                self.assertEqual(step["unset_environment"], ["MSWEA_GLOBAL_CONFIG_DIR"])
                self.assertIn("env -u MSWEA_GLOBAL_CONFIG_DIR ", step["shell"])
                self.assertNotIn("MSWEA_GLOBAL_CONFIG_DIR=", step["shell"])
        # Omitting an assignment alone is insufficient: env -u must also work with no overrides.
        self.assertEqual(shlex.split(planner.command_shell(["python", "-B"], {}, ["MSWEA_GLOBAL_CONFIG_DIR"])),
                         ["env", "-u", "MSWEA_GLOBAL_CONFIG_DIR", "python", "-B"])
        for unset, environment in ((["PATH"], {}), (["MSWEA_GLOBAL_CONFIG_DIR"], {"MSWEA_GLOBAL_CONFIG_DIR": "wrong"}),
                                   (["MSWEA_GLOBAL_CONFIG_DIR; touch BAD"], {})):
            with self.subTest(unset=unset), self.assertRaises(ValueError):
                planner.command_shell(["python"], environment, unset)

    def test_static_parser_contract_and_bridge_asts(self):
        self.assertIsInstance(planner.parser().parse_args(["--workspace", "/srv/synthetic"]).workspace, str)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            self.source_fixture(root)
            plan = planner.build_plan(root, "/srv/synthetic")
            self.assertIn("review-preflight", {s["id"] for s in plan["steps"]})
            target = root / planner.LEGACY / "research/pilot.py"
            target.write_text(target.read_text().replace("parser.add_argument('--execute')", "# removed declaration"))
            with self.assertRaisesRegex(ValueError, "unsupported CLI declarations"):
                planner.source_snapshot(root)
        for code in (planner.CHECK_REVIEW, planner.CHECK_INTERVAL):
            tree = ast.parse(code)
            imports = {n.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for n in node.names}
            self.assertLessEqual(imports, {"hashlib", "json", "pathlib", "sys"})
            self.assertFalse(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                                 and node.func.attr in {"write_text", "write_bytes", "unlink", "mkdir"} for node in ast.walk(tree)))

    def test_review_preflight_is_between_preparation_and_native_plan(self):
        steps = {s["id"]: s for s in self.build()["steps"]}
        self.assertLess(list(steps).index("review-prepare"), list(steps).index("review-preflight"))
        self.assertLess(list(steps).index("review-preflight"), list(steps).index("review-plan"))
        bridge = steps["review-preflight"]
        self.assertEqual(bridge["boundary"], "offline-check")
        self.assertEqual(bridge["argv"][-2], planner.CHECK_REVIEW)
        self.assertTrue(bridge["argv"][-1].endswith("/runs/review-fresh"))
        for name in ("review-plan", "review-execute"):
            self.assertEqual(steps[name]["requires"], ["review-preflight"])

    def test_review_preflight_exact_nine_without_mutation(self):
        for eligible in (0, 8, 9, 10):
            with self.subTest(eligible=eligible), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                self.review_fixture(root, eligible)
                before = {p.name: p.read_bytes() for p in root.iterdir()}
                if eligible == 9:
                    self.run_bridge(planner.CHECK_REVIEW, root)
                else:
                    with self.assertRaisesRegex(SystemExit, "exactly nine"):
                        self.run_bridge(planner.CHECK_REVIEW, root)
                self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir()})

    def test_review_preflight_rejects_silently_cap_excluded_tenth(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            # This is the actual pilot.prepare exception serialization, not a fictional tenth eligible row.
            rows = self.review_fixture(root, 9, "ValueError: too many eligible seeds")
            self.assertEqual(sum(r["eligible"] for r in rows), 9)
            before = {p.name: p.read_bytes() for p in root.iterdir()}
            with self.assertRaisesRegex(SystemExit, "max-seed/cap exclusion"):
                self.run_bridge(planner.CHECK_REVIEW, root)
            self.assertEqual(before, {p.name: p.read_bytes() for p in root.iterdir()})
            self.write_review_fixture(root, list(reversed(rows)))
            with self.assertRaisesRegex(SystemExit, "max-seed/cap exclusion"):
                self.run_bridge(planner.CHECK_REVIEW, root)  # inspect every row, not just position ten

    def test_review_preflight_rejects_bad_schema_and_status_binding(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rows = self.review_fixture(root)
            for mutation in (lambda r: r.pop(), lambda r: r[0].update(eligible=1),
                             lambda r: r[-1].update(reason=None),
                             lambda r: r[-1].update(instance_id=r[0]["instance_id"])):
                altered = copy.deepcopy(rows)
                mutation(altered)
                self.write_review_fixture(root, altered)
                with self.assertRaises(SystemExit):
                    self.run_bridge(planner.CHECK_REVIEW, root)
            self.review_fixture(root)
            (root / "cohort-status.json").write_text(planner.encoded(rows) + "\n")
            with self.assertRaisesRegex(SystemExit, "binding mismatch"):
                self.run_bridge(planner.CHECK_REVIEW, root)

    def test_profile_requires_exactly_four_seconds_synthetic_source(self):
        for interval in (3, 4, 4.0, 4.1, 7, True, "4"):
            with self.subTest(interval=interval), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary).resolve()
                self.source_fixture(root, interval)
                if type(interval) in (int, float) and interval == 4:
                    planner.build_plan(root, "/srv/synthetic")
                else:
                    with self.assertRaisesRegex(ValueError, "exactly 4 seconds"):
                        planner.build_plan(root, "/srv/synthetic")

    def test_interval_guard_rejects_supplied_and_authoritative_mismatch_without_writes(self):
        with tempfile.TemporaryDirectory() as temporary:
            ledger = Path(temporary) / "synthetic-ledger.jsonl"
            for supplied in ("4", "4.0", "7", "3", "nan", "inf", "bad"):
                for authoritative in (None, 4, 7):
                    with self.subTest(supplied=supplied, authoritative=authoritative):
                        if authoritative is None:
                            ledger.unlink(missing_ok=True)
                        else:
                            ledger.write_text(json.dumps({"event": "metadata", "version": 1, "scope": "synthetic",
                                "window": "synthetic", "allowance": 450, "min_interval_seconds": authoritative}) + "\n")
                        before = ledger.read_bytes() if ledger.exists() else None
                        if supplied in ("4", "4.0") and authoritative in (None, 4):
                            self.run_bridge(planner.CHECK_INTERVAL, supplied, ledger)
                        else:
                            with self.assertRaises(SystemExit):
                                self.run_bridge(planner.CHECK_INTERVAL, supplied, ledger)
                        self.assertEqual(before, ledger.read_bytes() if ledger.exists() else None)

    def test_every_generation_review_repair_command_has_interval_guard(self):
        for step in self.build()["steps"]:
            guarded = (step.get("group") in {"default", "high"}
                       or step["id"] in {f"default-{shard}-plan" for shard in "abcde"}
                       or step["id"] in {f"{stage}-{mode}" for stage in ("review", "repair") for mode in ("prepare", "plan", "execute")})
            if guarded:
                preflight = step["quota_preflight_argv"]
                self.assertEqual(preflight[4], planner.CHECK_INTERVAL)
                self.assertEqual(preflight[-2:], [{"env": "MINI_MIN_INTERVAL_SECONDS"}, {"env": "MINI_QUOTA_LEDGER"}])
                self.assertTrue(step["shell"].startswith(planner.command_shell(preflight, {}) + " && "))
                self.assertNotIn("MINI_MIN_INTERVAL_SECONDS", step["environment"])  # never silently replace supplied policy

    def test_recipe_readonly_bridge_asts_match_emitted_commands(self):
        recipe = (REPO / "report/replication.md").read_text()
        heredocs = [part.split("\n", 1)[1].split("\nPY\n", 1)[0]
                    for part in recipe.split("<<'PY'")[1:]]
        syntax = [ast.dump(ast.parse(code)) for code in heredocs]
        self.assertIn(ast.dump(ast.parse(planner.CHECK_INTERVAL)), syntax)
        self.assertIn(ast.dump(ast.parse(planner.CHECK_REVIEW)), syntax)
        for line in recipe.splitlines():
            if '"$P" -I -B "$B/research/' in line and ' grading ' not in line:
                self.assertTrue(line.startswith("check_interval && env -u MSWEA_GLOBAL_CONFIG_DIR "), line)
        self.assertIn('<<\'PY\' || exit 1', recipe)
        # The legacy CLI contract is inspected as an AST, never imported or run.
        tree = ast.parse((REPO / planner.LEGACY / "research/pilot.py").read_text())
        flags = {arg.value for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"
                 for arg in node.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)}
        self.assertIn("--prepare", flags)
        self.assertNotIn("--manifest", flags)
        self.assertIn("too many eligible seeds", {node.value for node in ast.walk(tree)
                                                  if isinstance(node, ast.Constant) and isinstance(node.value, str)})
        guide = (REPO / "implementation/REPRODUCE.md").read_text().split("## A.1.", 1)[0]
        for command in ("tools/analyze_operations.py --check", "python3 -I -B tools/analyze_operations.py\n"):
            self.assertIn(command, guide)
        for artifact in ("results/operational_intervals.csv", "results/experiment_spend.csv",
                         "results/operational_audit.json", "report/operations.md", "report/operator_attestations.json"):
            self.assertIn(artifact, guide)
        self.assertIn("Selected-run actual API cash charges were **$0.00** under free access", guide)
        self.assertIn("accurate recorded response prices total **$3.94 across 1,904 unique response IDs**", guide)
        self.assertIn("Latency analysis is omitted because severe provider limits, pacing, retries, tool execution and environment setup confound comparisons", guide)

    def test_stdout_only_default_creates_no_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            workspace = Path(temporary) / "not-created"
            stream = io.StringIO()
            with redirect_stdout(stream):
                planner.main(["--workspace", str(workspace)])
            self.assertFalse(workspace.exists())
            self.assertEqual(json.loads(stream.getvalue())["workspace"], str(workspace))
            self.assertEqual(list(Path(temporary).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
