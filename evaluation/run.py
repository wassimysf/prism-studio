"""Audit every generated case and count right and wrong answers."""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict

from evaluation.cases import every_case
from prism_studio.audit.checks import CHECKS
from tests.helpers import audit, check


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, default=40)
    parser.add_argument("--json", action="store_true", help="print the counts as JSON")
    arguments = parser.parse_args()
    started = time.perf_counter()
    counts: dict[str, dict[str, int]] = defaultdict(
        lambda: dict.fromkeys(("found", "missed", "false_alarm", "clear"), 0)
    )
    problems = []
    for case in every_case(arguments.seeds):
        status = check(audit(case.files, case.claim), case.check)["status"]
        if case.faulty:
            outcome = "found" if status == "contradiction" else "missed"
        else:  # anything but a clean "consistent" would cost a reviewer time
            outcome = "clear" if status == "consistent" else "false_alarm"
        counts[case.check][outcome] += 1
        if outcome in {"missed", "false_alarm"}:
            problems.append(f"{case.check} / {case.variant} / seed {case.seed}: {status}")
    if arguments.json:
        print(json.dumps(counts, indent=2))
    else:
        print(f"{'Check':<28}{'Faults found':>14}{'Faults missed':>15}{'Sound cleared':>15}{'False alarms':>14}")
        for item in CHECKS:
            c = counts[item.id]
            print(f"{item.title:<28}{c['found']:>14}{c['missed']:>15}{c['clear']:>15}{c['false_alarm']:>14}")
        total = sum(sum(c.values()) for c in counts.values())
        print(f"\n{total:,} cases in {time.perf_counter() - started:.0f} s")
    for problem in problems[:20]:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
