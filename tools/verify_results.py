#!/usr/bin/env python3
"""Recompute and verify all six generated artifacts, offline and without writes."""
from pathlib import Path
import runpy
import sys

if __name__ == '__main__':
    sys.argv = [str(Path(__file__).with_name('analyze.py')), '--check', *sys.argv[1:]]
    runpy.run_path(str(Path(__file__).with_name('analyze.py')), run_name='__main__')
