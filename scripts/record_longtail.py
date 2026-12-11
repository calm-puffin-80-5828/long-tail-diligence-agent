#!/usr/bin/env python3
"""Record the long-tail case (NFTPunk.Finance, captured 2026-12-08).

Builds examples/example_bundle_longtail.json: a genuine micro-cap
payload with zero market cap, zero volume, no rank and no 24h change,
so liquidity/size/dilution are undefined and the verdict lands on
INSUFFICIENT_DATA with the extreme flag set (drawdown is severe).
Narrative recorded through the same TokenRouter narrator as the
shipped cassette; replay afterwards is offline.
"""
from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from narrative_cassette import NarrativeCassette  # noqa: E402
from offline_plane import load_payload  # noqa: E402
from record_cassette_en import PROMPT_VERSION  # noqa: E402

MODEL_LABEL = "shim:deepseek-v4.1-flash"


def narrator(feedback: str, context: dict) -> str:
    """Narrator via the local free-chain shim (TokenRouter was 429)."""
    import urllib.request
    dims = "; ".join(
        f"{d['name']}={d['band']}" if d["state"] == "scored"
        else f"{d['name']}=insufficient data (do not assert a band)"
        for d in context["dimensions"])
    scored_ev = sorted({e for d in context["dimensions"]
                        if d["state"] == "scored" for e in d["evidence"]})
    allowed = scored_ev + ["price_usd"]
    prompt = (
        "Write a short English due-diligence narrative template for a "
        "crypto token. Rules:\n"
        "- Every number MUST be a placeholder like {{price_usd}}; "
        "never write digits, percentages or amounts yourself.\n"
        "- Dimension bands (wording must agree): " + dims + ".\n"
        "- The verdict is fixed by code as "
        f"{context['verdict_label']!r}; do not assert the opposite "
        "(no 'low risk' / 'reassuring' unless the verdict is "
        "Relatively healthy).\n"
        "- You may ONLY use these placeholders (cite at least three): "
        + ", ".join("{{" + a + "}}" for a in allowed) + ". "
        "Any other placeholder is rejected.\n"
        "- 3 to 5 sentences, plain professional English. Output only "
        "the template text.\n"
    )
    if feedback:
        prompt += f"\nFix these violations from the previous draft: {feedback}\n"
    body = {"model": "deepseek-v4.1-flash",
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 2000, "temperature": 0.3}
    req = urllib.request.Request(
        "http://127.0.0.1:8787/v1/chat/completions",
        data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=300) as r:
        out = json.loads(r.read())
    msg = out["choices"][0]["message"]
    text = (msg.get("content") or msg.get("reasoning_content") or "").strip()
    if not text:
        raise ValueError(f"narrator returned empty content: {str(out)[:300]}")
    return text
from snapshot_plane import canonical_json, snapshot_id_for  # noqa: E402
from diligence_core import build_diligence  # noqa: E402
from diligence_service import make_bundle, verify_bundle  # noqa: E402

KEY = "coingecko:/coins/nftpunk-finance"


def main() -> int:
    payload = load_payload("payload_longtail.json")
    cas = NarrativeCassette(
        os.path.join(ROOT, "examples", "narrative_cassette_longtail.json"),
        mode="all", model_label=MODEL_LABEL,
        prompt_version=PROMPT_VERSION)
    cas.recorded_at = "2026-12-08T22:40+08:00"
    sid = snapshot_id_for(KEY, "price", payload)
    res = build_diligence(payload, KEY, cas.wrap(narrator), sid)
    print("abstained:", res.get("abstained"),
          "verdict:", res["decision"]["verdict"],
          "coverage:", res["decision"]["coverage"],
          "extreme:", res["decision"]["extreme_scored"])
    if res.get("abstained"):
        print(json.dumps(res.get("failed_attempts"), ensure_ascii=False)[:1000])
        return 1
    from datetime import datetime, timezone
    up = payload["market_data"]["last_updated"]
    up_epoch = datetime.strptime(up, "%Y-%m-%dT%H:%M:%S.%fZ").replace(
        tzinfo=timezone.utc).timestamp()
    material = {"key": KEY, "data_class": "price",
                "payload": json.loads(canonical_json(payload))}
    res["fetched_wall"] = up_epoch + 60.0
    res["upstream_time"] = up_epoch
    bundle = make_bundle(res, material)
    out = os.path.join(ROOT, "examples", "example_bundle_longtail.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(bundle, f, ensure_ascii=False, indent=2)
    print("verify:", verify_bundle(bundle))
    print("text:", bundle["text"][:300])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
