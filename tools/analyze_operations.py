#!/usr/bin/env python3
"""Generate or verify four offline audit outputs using Python 3.12+.

Reads report/operator_attestations.json as user testimony, not provider evidence.
Outputs: results/operational_intervals.csv, results/experiment_spend.csv,
results/operational_audit.json and report/operations.md.
"""
import argparse
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))  # Explicit trusted workspace path, also under -I.

from study.accounting import EvidenceError
from study.operational_audit import generate


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', type=Path, default=REPO,
                        help='Repository-contained root for the four fixed relative artifact paths')
    parser.add_argument('--check', action='store_true', help='Read-only deterministic output check')
    args = parser.parse_args(argv)
    try:
        count = generate(args.output_root, check=args.check)
    except (EvidenceError, OSError, KeyError, TypeError, ValueError) as exc:
        print(f'operational audit error: {exc}', file=sys.stderr)
        return 1
    print(f'{"Verified" if args.check else "Generated"} {count} offline operational audit artifacts')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
