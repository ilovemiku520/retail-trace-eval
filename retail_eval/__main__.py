"""Command-line entry point for offline retail trace comparisons."""

import argparse
import sys
from pathlib import Path

from .inputs import load_rows
from .report import compare, export, render


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path, help="trusted tasks and state oracles (JSONL)")
    parser.add_argument("baseline", type=Path, help="original trace file (JSONL)")
    parser.add_argument("changed", type=Path, help="candidate trace file (JSONL)")
    parser.add_argument("--out", type=Path, help="create a new directory with full results")
    parser.add_argument("--fail-on-regression", action="store_true",
                        help="exit 1 if a previously passing case fails")
    args = parser.parse_args(argv)
    try:
        cases = load_rows(args.cases)
        baseline = load_rows(args.baseline, cases)
        changed = load_rows(args.changed, cases)
        report, review = compare(cases, baseline, changed)
        summary = render(report)
        if args.out:
            export(args.out, report, review, summary)
    except (OSError, ValueError, RecursionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(summary)
    return int(args.fail_on_regression and report["summary"]["transitions"]["regressed"] > 0)


if __name__ == "__main__":
    sys.exit(main())
