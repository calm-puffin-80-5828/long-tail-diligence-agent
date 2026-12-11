#!/usr/bin/env python3
"""Assert every number quoted in README.md against live sources.

Sources: demo/sealed-acceptance.json (tests, tampers, artifact
sha256), the test suite itself (per-file counts), dist zip bytes,
and the shipped bundles (verdicts, composite, rubric version).
Exit 1 with a named mismatch list on any drift.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
    sealed = json.load(open(os.path.join(
        ROOT, "demo", "sealed-acceptance.json"), encoding="utf-8"))
    outcome = sealed["outcome"]
    problems = []

    def expect(needle, what):
        if needle not in readme:
            problems.append(f"README missing {what}: {needle!r}")

    # test counts: sealed vs live suite vs README
    out = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        cwd=ROOT, capture_output=True, text=True)
    m = re.search(r"Ran (\d+) tests", out.stderr)
    live = int(m.group(1)) if m else -1
    if live != outcome["tests_run"]:
        problems.append(f"sealed tests_run={outcome['tests_run']} live={live}")
    if "OK" not in out.stderr.splitlines()[-1]:
        problems.append("live test suite is not OK")
    expect(f"{live} tests", "total test count")
    verbose = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-v"],
        cwd=ROOT, capture_output=True, text=True)
    for mod in ("test_diligence_core", "test_diligence_service",
                "test_narrative_cassette", "test_demo_rehearsal"):
        cnt = len(re.findall(rf"\({mod}\.", verbose.stderr))
        expect(f"**{cnt} tests, all pass**", f"{mod} count")

    # artifact sha: sealed vs bytes vs README
    sha = hashlib.sha256(open(os.path.join(
        ROOT, "dist", "long-tail-evidence.zip"), "rb").read()).hexdigest()
    if sha != outcome["artifact_sha256"]:
        problems.append("sealed artifact_sha256 != dist zip bytes")
    expect(sha, "artifact sha256")

    # bundles: verdicts + composite + rubric quoted in README
    for name, verdict in (("example_bundle.json", "CAUTION"),
                          ("example_bundle_solana.json", "WATCH"),
                          ("example_bundle_longtail.json",
                           "INSUFFICIENT_DATA")):
        b = json.load(open(os.path.join(ROOT, "examples", name),
                           encoding="utf-8"))
        d = b["decision"]
        if d["verdict"] != verdict:
            problems.append(f"{name} verdict {d['verdict']} != {verdict}")
        expect(d["rubric_version"], f"{name} rubric version")
    bonk = json.load(open(os.path.join(
        ROOT, "examples", "example_bundle.json"), encoding="utf-8"))
    expect(f"{bonk['decision']['composite']:.2f}", "BONK composite")

    # tamper count
    expect(f"{outcome['tampers_caught']}/4 tampers", "tamper count")

    if problems:
        print("README FACTS DRIFT:")
        for p in problems:
            print(" -", p)
        return 1
    print(f"README facts OK: {live} tests, artifact {sha[:12]}…, "
          f"3 bundles, rubric pinned")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
