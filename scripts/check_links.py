"""Check report/report.html: every number link lands on a real source.

Asserts: each href="#src-..." has a matching id, and each source
section carries an origin (CoinGecko field path, derivation
formula, or rubric origin). Exit 0 only if all links resolve.

Run:  python3 scripts/check_links.py
"""
from __future__ import annotations

import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)


def main() -> int:
    path = os.path.join(ROOT, "report", "report.html")
    text = open(path, encoding="utf-8").read()
    hrefs = re.findall(r'href="#(src-[^"]+)"', text)
    ids = set(re.findall(r'id="(src-[^"]+)"', text))
    sections = dict(re.findall(
        r'<section class="source" id="(src-[^"]+)">(.*?)</section>',
        text, re.S))
    problems = []
    if not hrefs:
        problems.append("no number links found (vacuous pass refused)")
    if not sections:
        problems.append("no source sections found")
    for h in sorted(set(hrefs)):
        if h not in ids:
            problems.append(f"link target missing: #{h}")
    for sid, body in sections.items():
        if "origin" not in body:
            problems.append(f"source section {sid} has no origin row")
        elif not ("coingecko:/coins/" in body or "formula" in body
                  or "rubric:" in body):
            problems.append(f"source section {sid} origin unrecognized")
    print(f"links: {len(hrefs)} total, {len(set(hrefs))} distinct; "
          f"source sections: {len(sections)}")
    if problems:
        for p in problems:
            print(f"FAIL {p}")
        return 1
    print("RESULT: PASS - every number link resolves to a source "
          "section with an origin")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
