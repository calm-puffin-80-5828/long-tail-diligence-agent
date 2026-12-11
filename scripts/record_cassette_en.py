#!/usr/bin/env python3
"""Re-record the narrative cassette in English (2026-12-08).

Product language switch: verdict labels, dimension bands and the
narrative are now English (Superteam judges read English). The old
cassette keys bind to the Chinese band strings in context, so a fresh
cassette is recorded with prompt_version narrative-prompt-2 using the
same real narrator model (TokenRouter DeepSeek free). The reward
gate still decides what passes; drafts that fail are recorded as part
of the refine trajectory, exactly like the original cassette.

After recording: rebuild example_bundle.json (BONK) via the service
make_bundle path, rebuild report.html, run the full test suite and
tamper repro. Run from the submission repo root.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")

from dynamic_credentials import add_surrogate_to_request, read_json_response  # noqa: E402
from narrative_cassette import NarrativeCassette  # noqa: E402
from offline_plane import BONK_KEY, SOLANA_KEY, load_payload, make_plane  # noqa: E402
from diligence_service import make_bundle, snapshot_material_from  # noqa: E402
from diligence_core import build_diligence_v5  # noqa: E402

MODEL = "deepseek/deepseek-v4.1-flash-1017-free"
MODEL_LABEL = "tokenrouter:deepseek/deepseek-v4.1-flash-1017-free"
PROMPT_VERSION = "narrative-prompt-2"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        raise RuntimeError("redirect refused")


def narrator(feedback: str, context: dict) -> str:
    dims = "; ".join(
        f"{d['name']}={d['band']}" if d["state"] == "scored"
        else f"{d['name']}=insufficient data (do not assert a band)"
        for d in context["dimensions"])
    prompt = (
        "Write a short English due-diligence narrative template for a "
        "crypto token report. Hard rules:\n"
        "- Every number must be a placeholder like {{price_usd}}; "
        "never write a bare digit or number word.\n"
        "- Cite at least four placeholders, including scored-dimension "
        "evidence.\n"
        "- Use these exact band phrases where you describe a dimension, "
        f"verbatim: {dims}.\n"
        f"- The verdict is fixed by code as {context['verdict_label']!r}; "
        "never assert the opposite (no 'low risk', 'safe', or "
        "'reassuring' unless the verdict is Relatively healthy).\n"
        "- Available placeholders: "
        + ", ".join(context["fact_ids"]) + ".\n"
        "- 3 to 5 sentences, plain professional English. Output only "
        "the template text.\n"
    )
    if feedback:
        prompt += f"\nFix these violations from the previous draft: {feedback}\n"
    body = {"model": MODEL,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": 6000, "temperature": 0.3}
    req = urllib.request.Request(
        "https://api.tokenrouter.com/v1/chat/completions",
        data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    add_surrogate_to_request(req, "custom.tokenrouter",
                             allowed_hosts=["api.tokenrouter.com"])
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=300) as r:
        out = read_json_response(r)
    msg = out["choices"][0]["message"]
    text = (msg.get("content") or "").strip()
    if not text:
        raise ValueError(f"narrator returned empty content: {str(out)[:300]}")
    return text


def main() -> int:
    cas_path = os.path.join(ROOT, "examples", "narrative_cassette.json")
    backup = cas_path + ".zh-20261206.bak"
    if os.path.exists(cas_path) and not os.path.exists(backup):
        os.rename(cas_path, backup)
        print("old cassette backed up:", backup)
    cas = NarrativeCassette(cas_path, mode="all",
                            model_label=MODEL_LABEL,
                            prompt_version=PROMPT_VERSION)
    cas.recorded_at = "2026-12-08T15:30+08:00"
    llm = cas.wrap(narrator)

    plane = make_plane(os.path.join(ROOT, "hidden-record.db"))
    results = {}
    for key, name in ((BONK_KEY, "bonk"), (SOLANA_KEY, "solana")):
        res = build_diligence_v5(plane, key, llm)
        results[name] = res
        print(name, "abstained:", res.get("abstained"),
              "verdict:", res.get("decision", {}).get("verdict"))
        if res.get("abstained"):
            print("  failed attempts:", json.dumps(
                res.get("failed_attempts"), ensure_ascii=False)[:800])
    print("cassette stats:", cas.stats)
    bonk = results["bonk"]
    if bonk.get("abstained"):
        print("BONK abstained; bundle not rebuilt")
        return 1
    bundle = make_bundle(bonk, snapshot_material_from(
        plane.get(bonk["snapshot_id"])))
    out = os.path.join(ROOT, "examples", "example_bundle.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(bundle, f, ensure_ascii=False, indent=2)
    print("bundle rebuilt:", out)
    print("text:", bundle["text"][:400])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
