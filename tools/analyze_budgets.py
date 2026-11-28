#!/usr/bin/env python3
"""Generate retrospective total-query-budget replay artifacts, entirely offline."""
import argparse
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from study.accounting import EvidenceError
from study.budgets import BUDGETS, validate_budgets
from study.budget_output import (
    ARTIFACTS, immutable_input_roots, publish_results, render_results,
    validate_output, verify_results,
)


def parse_budgets(value):
    """Parse a comma-separated list of positive unique total query caps."""
    try:
        return validate_budgets(tuple(int(part.strip()) for part in value.split(',')))
    except (EvidenceError, ValueError) as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence', type=Path, default=REPO / 'evidence')
    parser.add_argument('--grader', type=Path, default=None)
    parser.add_argument('--output', type=Path, default=REPO / 'results')
    parser.add_argument('--budgets', type=parse_budgets, default=BUDGETS,
                        help='Comma-separated positive unique total caps (default: 20,30,50,75,100,130,160)')
    parser.add_argument('--check', action='store_true', help='Read-only byte-for-byte reproducibility check')
    args = parser.parse_args(argv)
    try:
        protected_roots = immutable_input_roots(args.evidence, args.grader)
        validate_output(args.output, protected_roots)
        content = render_results(args.evidence, args.grader, args.budgets)
        if args.check:
            verify_results(content, args.output)
        else:
            publish_results(content, args.output, protected_roots=protected_roots)
    except (EvidenceError, OSError, KeyError, TypeError, ValueError) as exc:
        print(f'budget analysis error: {exc}', file=sys.stderr)
        return 1
    print(('Verified' if args.check else 'Generated') +
          f' {len(ARTIFACTS)} offline budget artifacts in {args.output.resolve()}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
