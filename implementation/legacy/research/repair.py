#!/usr/bin/env python3
"""Isolated sparse-repair entry point; does not change the archived review launcher.

python -I -B research/repair.py {prepare,plan,execute} ...
python -I -B research/repair.py grading {prepare,grade,collect,report} ...
"""
from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path
import sys


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    name = '_trusted_sparse_repair'
    if name not in sys.modules:
        root = Path(__file__).resolve().parent
        spec = importlib.util.spec_from_file_location(name, root / '__init__.py',
                                                     submodule_search_locations=[str(root)])
        if spec is None or spec.loader is None:
            raise RuntimeError('cannot load trusted sparse repair package')
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    grading = args[:1] == ['grading']
    module = 'repair_grading' if grading else 'conditional_repair'
    return importlib.import_module(name + '.' + module).main(args[1:] if grading else args)


if __name__ == '__main__':
    raise SystemExit(main())
