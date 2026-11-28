#!/usr/bin/env python3
"""Regenerate the offline evidence study; runnable with Python -I -B."""
import argparse
from pathlib import Path
import sys

# -I deliberately excludes CWD and PYTHONPATH. Add only our trusted package root.
REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from study.accounting import EvidenceError
from study.output import (
    ARTIFACTS, immutable_input_roots, publish_results, render_results,
    validate_output, verify_results,
)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence', type=Path, default=REPO / 'evidence',
                        help='Evidence base containing runs/{run} (default: repository evidence)')
    parser.add_argument('--grader', type=Path, default=None,
                        help='Directory containing eval-001 and other grader runs (default: EVIDENCE/grader)')
    parser.add_argument('--output', '--results', type=Path, default=REPO / 'results',
                        help='Generated results directory (default: repository results)')
    parser.add_argument('--check', action='store_true', help='Verify byte-for-byte reproducibility without writing')
    args = parser.parse_args(argv)
    try:
        protected_roots = immutable_input_roots(args.evidence, args.grader)
        validate_output(args.output, protected_roots)
        content = render_results(args.evidence, args.grader)
        if args.check:
            verify_results(content, args.output)
        else:
            publish_results(content, args.output, protected_roots=protected_roots)
    except (EvidenceError, OSError, KeyError, TypeError, ValueError) as exc:
        print(f'analysis error: {exc}', file=sys.stderr)
        return 1
    print(('Verified' if args.check else 'Generated') + f' {len(ARTIFACTS)} offline artifacts in {args.output.resolve()}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
