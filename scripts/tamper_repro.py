"""One-command tamper reproduction (offline, no network, no API key).

Builds a diligence bundle from the bundled BONK payload (narrative
replayed from the shipped cassette — real LLM output recorded
2026-12-06, replayed deterministically, no network), verifies
the clean bundle, then injects four tamper classes and checks that
verification names the failure and /render refuses with HTTP 422:

  1. text_digit_flip        one digit changed in the narrative text
  2. verdict_flip_rehashed  verdict flipped, digest recomputed
  3. anchor_swap_rehashed   two anchor fact_ids swapped, digest recomputed
  4. material_flip_rehashed embedded snapshot payload price changed,
                            digest recomputed (single-bundle verify)

The shipped example bundle is verified with no snapshot store at
all: the bundle carries its own verification material.

Exit code 0 only if the clean bundle verifies AND all four
tampers are caught. Run:  python3 scripts/tamper_repro.py
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(os.path.dirname(_HERE), "src"))

from diligence_core import build_diligence_v5  # noqa: E402
from diligence_service import (  # noqa: E402
    bundle_digest, make_bundle, serve_diligence, snapshot_material_from,
    verify_bundle)
from offline_plane import BONK_KEY, cassette_llm_factory, load_bundle, make_plane  # noqa: E402


def post(base: str, path: str, obj: dict):
    req = urllib.request.Request(
        base + path, data=json.dumps(obj).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        plane = make_plane(os.path.join(tmp, "snap.db"))
        try:
            result = build_diligence_v5(plane, BONK_KEY,
                                        cassette_llm_factory())
            if result["abstained"]:
                print(f"FAIL build abstained: {result['reason']}")
                return 1
            bundle = make_bundle(
                result, snapshot_material_from(
                    plane.get(result["snapshot_id"])))
            d = bundle["decision"]
            print(f"built bundle: verdict={d['verdict']} "
                  f"composite={d['composite']} coverage={d['coverage']} "
                  f"digest={bundle['bundle_digest'][:16]}...")

            shipped = load_bundle()
            v0 = verify_bundle(shipped)  # no store: single-bundle offline
            print(f"shipped examples/example_bundle.json verifies "
                  f"without a snapshot store: ok={v0['ok']}")
            if not v0["ok"]:
                failures.append("shipped example bundle failed verification")

            tampers = {}
            t1 = copy.deepcopy(bundle)
            exact = next(a["exact"] for a in t1["anchors"]
                         if a["fact_id"] == "price_usd")
            flipped = exact[:-1] + ("9" if exact[-1] != "9" else "8")
            t1["text"] = t1["text"].replace(exact, flipped, 1)
            tampers["text_digit_flip"] = t1

            t2 = copy.deepcopy(bundle)
            t2["decision"]["verdict"] = "RELATIVELY_HEALTHY"
            t2["decision"]["verdict_label"] = "相对健康"
            t2["bundle_digest"] = bundle_digest(t2)
            tampers["verdict_flip_rehashed"] = t2

            t3 = copy.deepcopy(bundle)
            t3["anchors"][0]["fact_id"], t3["anchors"][1]["fact_id"] = (
                t3["anchors"][1]["fact_id"], t3["anchors"][0]["fact_id"])
            t3["bundle_digest"] = bundle_digest(t3)
            tampers["anchor_swap_rehashed"] = t3

            t4 = copy.deepcopy(bundle)
            t4["snapshot_material"]["payload"]["market_data"][
                "current_price"]["usd"] = 999.0
            t4["bundle_digest"] = bundle_digest(t4)
            tampers["material_flip_rehashed"] = t4
            v4 = verify_bundle(t4)  # caught even with no store present
            named4 = [f["check"] for f in v4["failures"]]
            print(f"tamper material_flip_rehashed (no store): "
                  f"ok={v4['ok']} failed={named4}")
            if v4["ok"] or "snapshot_material" not in named4:
                failures.append("material tamper not caught offline")

            with serve_diligence(plane, cassette_llm_factory()) as server:
                base = f"http://127.0.0.1:{server.server_address[1]}"
                status, body = post(base, "/verify", {"bundle": bundle})
                v = json.loads(body)
                print(f"clean bundle /verify: HTTP {status} ok={v['ok']}")
                if not v["ok"]:
                    failures.append("clean bundle failed verification")
                status, _ = post(base, "/render", {"bundle": bundle})
                print(f"clean bundle /render: HTTP {status} (expect 200)")
                if status != 200:
                    failures.append("clean bundle render refused")

                for name, tb in tampers.items():
                    status, body = post(base, "/verify", {"bundle": tb})
                    v = json.loads(body)
                    named = [f["check"] for f in v["failures"]]
                    print(f"tamper {name}: ok={v['ok']} failed={named}")
                    for f in v["failures"]:
                        print(f"  [{f['check']}] {f['detail'][:160]}")
                    status, _ = post(base, "/render", {"bundle": tb})
                    print(f"  /render -> HTTP {status} (expect 422)")
                    if v["ok"] or status != 422:
                        failures.append(f"tamper {name} not caught")
        finally:
            plane.store.close()

    if failures:
        print("RESULT: FAIL - " + "; ".join(failures))
        return 1
    print("RESULT: PASS - clean bundle verifies, 4/4 tampers caught, "
          "tampered renders refused with 422")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
