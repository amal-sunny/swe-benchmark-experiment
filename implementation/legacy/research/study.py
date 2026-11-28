#!/usr/bin/env python3
"""Isolated entry point: python -I -B research/study.py {phase0,pilot,cache,review-compare}."""
from __future__ import annotations

import argparse
import importlib
import importlib.util
from pathlib import Path
import sys


def package():
    name = "_trusted_inference_study"
    root = Path(__file__).resolve().parent
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, root / "__init__.py", submodule_search_locations=[str(root)])
        if spec is None or spec.loader is None:
            raise RuntimeError("cannot load trusted study package")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return name


def cache_main(name, argv):
    parser = argparse.ArgumentParser(description="Offline modeled cache scenarios; never change recorded spend")
    parser.add_argument("--input", required=True, help="phase metrics, explicit rates and eligible prefix counts JSON")
    parser.add_argument("--output", required=True, help="fresh JSON under baseline runs/ or .runtime/")
    args = parser.parse_args(argv)
    common = importlib.import_module(name + ".common")
    model = importlib.import_module(name + ".cache_model")
    source, output = map(common.runtime_path, (args.input, args.output))
    common.outside_prepared(output, common.runtime_path(".runtime/prepared"))
    common.require(not output.exists() and source != output, "fresh cache output required")
    value = common.read_json(source)
    common.require(isinstance(value.get("eligibility_provenance"), str)
                   and bool(value["eligibility_provenance"].strip()), "eligibility provenance required")
    result = model.model_standalone_policy(
        value["prefix"], value["phases"], rates=model.Rates(**value["rates"]),
        eligible_prefix_tokens=value["eligible_prefix_tokens"],
        cached_eligible_tokens=value.get("cached_eligible_tokens"))
    result["eligibility_provenance"] = value["eligibility_provenance"]
    result["input_sha256"] = common.digest(common.read_regular(source))
    output.parent.mkdir(parents=True, exist_ok=True)
    common.baseline.write_new(output, common.json_bytes(result))
    print(str(output))
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("phase0", "pilot", "cache", "review-compare"))
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(argv[:1])
    rest = argv[1:]
    name = package()
    if args.command == "cache":
        return cache_main(name, rest)
    if args.command == "review-compare":
        return importlib.import_module(name + ".review_compare").main(rest)
    module = importlib.import_module(name + "." + args.command)
    if args.command == "pilot":
        return module.main(rest)
    sys.argv = [str(Path(__file__)), *rest]
    return module.main()


if __name__ == "__main__":
    raise SystemExit(main())
