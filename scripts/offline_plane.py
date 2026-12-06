"""Offline replay helpers shared by the submission scripts.

The bundled payloads are real CoinGecko responses captured on
2026-12-05 (see examples/). Freshness gates are evaluated at capture
time by pinning the plane clocks to the payload's own upstream
timestamp, so every script runs offline, with no network and no API
key, at any later date. This mirrors the fake-clock pattern used by
the test suite.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from durable_plane import DurablePlane, DurableSnapshot, DurableSnapshotStore  # noqa: E402
from snapshot_plane import canonical_json, snapshot_id_for  # noqa: E402

BONK_KEY = "coingecko:/coins/bonk"
SOLANA_KEY = "coingecko:/coins/solana"


def load_payload(name: str) -> dict:
    with open(os.path.join(ROOT, "examples", name), encoding="utf-8") as f:
        return json.load(f)


def load_bundle() -> dict:
    with open(os.path.join(ROOT, "examples", "example_bundle.json"),
              encoding="utf-8") as f:
        return json.load(f)


def upstream_epoch(payload: dict) -> float:
    raw = payload["market_data"]["last_updated"]
    return datetime.strptime(raw, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
        tzinfo=timezone.utc).timestamp()


def make_plane(db_path: str) -> DurablePlane:
    """Plane whose fetcher serves the bundled payloads, clocks pinned
    60 seconds after the BONK payload's upstream timestamp.

    The snapshot store is seeded with the shipped bundle's snapshot
    exactly as captured (same fetched_wall / upstream_time), so the
    shipped receipt verifies offline: verification binds bundle
    times to snapshot times, and a re-fetch at a different wall
    clock would rightly fail that binding."""
    payloads = {BONK_KEY: load_payload("payload_bonk.json"),
                SOLANA_KEY: load_payload("payload_solana.json")}
    bundle = load_bundle()
    wall = upstream_epoch(payloads[BONK_KEY]) + 60.0
    store = DurableSnapshotStore(db_path)
    payload = payloads[BONK_KEY]
    snap = DurableSnapshot(
        snapshot_id=snapshot_id_for(BONK_KEY, "price", payload),
        key=BONK_KEY, data_class="price",
        fetched_mono=1000.0, first_fetched_mono=1000.0,
        fetched_wall=bundle["fetched_wall"],
        first_fetched_wall=bundle["fetched_wall"],
        upstream_time=bundle["upstream_time"],
        boot_id=store.boot_id,
        payload_json=canonical_json(payload))
    if snap.snapshot_id != bundle["snapshot_id"]:
        raise ValueError("bundled payload does not hash to the shipped "
                         "bundle's snapshot_id")
    store.put(snap)
    return DurablePlane(lambda k: payloads[k], store,
                        clock=lambda: 1000.0,
                        sleeper=lambda s: None,
                        wall_clock=lambda: wall)


def scripted_llm_factory():
    """Deterministic stand-in narrator (same script as the 2026-12-05
    live demo): draft 1 contains a bare number and is rejected by
    name; draft 2 uses only placeholders and passes the reward gate.
    Verification never re-runs this function."""
    state = {"calls": 0}

    def llm(feedback, context):
        state["calls"] += 1
        if state["calls"] == 1:
            return ("该代币现价约 140 美元, 市值 {{market_cap_usd}}, "
                    "成交额 {{volume_24h_usd}}。")
        dims = {d["name"]: d for d in context["dimensions"]}
        parts = ["现价 {{price_usd}}, 市值 {{market_cap_usd}}, "
                 "二十四小时成交额 {{volume_24h_usd}}。"]
        if dims["liquidity"]["state"] == "scored":
            parts.append(f"流动性维度为{dims['liquidity']['band']}, "
                         "量市比 {{volume_to_mcap}}。")
        if dims["dilution"]["state"] == "scored":
            parts.append(f"稀释维度为{dims['dilution']['band']}, "
                         "市值与 FDV 之比 {{mcap_to_fdv}}。")
        else:
            parts.append("FDV 数据缺失, 稀释维度无法判定, "
                         "本报告不对其下结论。")
        if dims["drawdown"]["state"] == "scored":
            parts.append("距历史高点 {{ath_change_pct}}, "
                         f"回撤维度为{dims['drawdown']['band']}。")
        return "".join(parts)

    return llm
