#!/usr/bin/env python3
"""Isolated-mode, preparation-only entry point. There is intentionally no execute option."""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys


def _trusted_package():
    # -I does not add this directory (or cwd) to sys.path. Load our known package
    # explicitly instead of allowing arbitrary cwd/PYTHONPATH module shadowing.
    name = "_native_paired_research"
    root = Path(__file__).resolve().parent
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, root / "__init__.py", submodule_search_locations=[str(root)]
        )
        if spec is None or spec.loader is None:
            raise RuntimeError("cannot load trusted research package")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return name


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Prepare native shared-A research bundles; no live driver is shipped.")
    commands = result.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="freeze a supported native seed and paired plans, without execution")
    prepare.add_argument("--experiment", choices=("review-repair",), default="review-repair",
                         help="shared-A review/repair only; full-solve budget awareness uses "
                              "baseline.py run --budget-aware")
    prepare.add_argument("--seed-run", required=True, help="native run containing preds.json and IID/IID.traj.json")
    prepare.add_argument("--instance-id", required=True, help="one exact pinned Lite instance")
    prepare.add_argument("--public-checks", required=True, help="operator JSON mapping IID to nonempty argv arrays")
    prepare.add_argument("--output", required=True, help="new bundle under baseline runs/ or .runtime/")
    prepare.add_argument("--prepared-dir", default=".runtime/prepared", help="validated safe baseline inputs")
    return result


def main(argv: list[str] | None = None) -> int:
    arguments = parser().parse_args(argv)
    from importlib import import_module
    package = _trusted_package()
    common = import_module(package + ".common")
    seeds = import_module(package + ".seeds")
    try:
        result = seeds.prepare_seed(arguments.seed_run, arguments.instance_id, arguments.public_checks,
                                    arguments.output, arguments.prepared_dir, experiment=arguments.experiment)
    except (ValueError, TypeError, KeyError, OSError) as error:
        detail = str(error) if isinstance(error, (common.ResearchError, common.baseline.BaselineError)) else type(error).__name__
        print(json.dumps({"mode": "prepare_only", "error": detail}), file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["eligible"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
