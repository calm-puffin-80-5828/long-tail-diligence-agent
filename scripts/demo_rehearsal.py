"""Recording-day rehearsal: every demo step, repeated, gated.

Runs each storyboard step cold + warmup + N measured times, each in
a fresh copy of this submission tree, and fails unless every step
is deterministically correct within its time budget (see
src/demo_rehearsal.py for the gate rules). Offline, no API key.

Run:  python3 scripts/demo_rehearsal.py [--runs 5]
Exit 0 only if the rehearsal gate passes.
"""
from __future__ import annotations

import argparse
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from demo_rehearsal import (  # noqa: E402
    Step, format_report, gate_passes, run_rehearsal, subprocess_runner,
)

STEPS = [
    Step("build_report", ("scripts/build_report.py",), budget_s=10.0,
         markers=("bundle verified ok",),
         output_files=("report/report.html",),
         hash_files=("report/report.html",)),
    Step("check_links", ("scripts/check_links.py",), budget_s=10.0,
         markers=("RESULT: PASS",)),
    # tamper_repro builds a fresh bundle per run; its digest binds the
    # build timestamp, so the printed digest hex varies by design.
    # Normalize only the digest hex in stdout, and pin determinism to
    # the shipped bundle bytes via hash_files instead.
    Step("tamper_repro", ("scripts/tamper_repro.py",), budget_s=30.0,
         markers=("RESULT: PASS", "4/4 tampers caught"),
         hash_files=("examples/example_bundle.json",),
         normalize=(r"digest=[0-9a-f]+", r"[0-9a-f]{16}…")),
    Step("show_source", ("scripts/show_source.py", "price_usd"), budget_s=10.0,
         markers=("fact:      price_usd", "origin:")),
]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=5,
                        help="measured runs per step (>=3, default 5)")
    parser.add_argument("--warmups", type=int, default=1)
    args = parser.parse_args()
    verdicts, _ = run_rehearsal(
        STEPS, subprocess_runner(ROOT, python=sys.executable),
        runs=args.runs, warmups=args.warmups)
    print(format_report(verdicts))
    return 0 if gate_passes(verdicts) else 1


if __name__ == "__main__":
    raise SystemExit(main())
