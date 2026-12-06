"""CLI source lookup: where did one report number come from?

Usage:
  python3 scripts/show_source.py price_usd
  python3 scripts/show_source.py --list

Reads examples/example_bundle.json (the shipped, verifiable BONK
receipt) and prints the fact's origin field path, raw value, and
derivation formula for computed facts, plus the snapshot the fact
was derived from.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)

from offline_plane import load_bundle  # noqa: E402


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def main(argv: list) -> int:
    bundle = load_bundle()
    prov = {p["fact_id"]: p for p in bundle["provenance"]}
    if not argv or argv[0] == "--list":
        print("facts in examples/example_bundle.json:")
        for fid in prov:
            print(f"  {fid}")
        print("usage: python3 scripts/show_source.py <fact_id>")
        return 0
    fid = argv[0]
    if fid not in prov:
        print(f"unknown fact {fid!r}; try --list", file=sys.stderr)
        return 2
    p = prov[fid]
    d = bundle["decision"]
    print(f"fact:      {fid}")
    print(f"value:     {p['value']} ({p['unit']})")
    origin = p["origin"]
    if "  <- " in origin:
        formula, inputs = origin.split("  <- ", 1)
        print(f"formula:   {formula}")
        print(f"inputs:    {inputs}")
    else:
        print(f"origin:    {origin}")
    print(f"snapshot:  {bundle['snapshot_id']}")
    print(f"decision:  {d['decision_id']} (rubric {d['rubric_version']})")
    print(f"captured:  fetched {iso(bundle['fetched_wall'])}, "
          f"upstream {iso(bundle['upstream_time'])}")
    print(f"digest:    {bundle['bundle_digest']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
