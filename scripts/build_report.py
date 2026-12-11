"""Build report/report.html: the clickable source-linked report.

Every number in the narrative is a link to a same-page source
section showing the CoinGecko field path it came from, the raw
payload value, and the derivation formula for computed facts.

The report is rendered only after the shipped bundle passes
offline verification (fail-closed, same rule as POST /render).
Offline: uses examples/ payloads, no network, no API key.

Run:  python3 scripts/build_report.py
"""
from __future__ import annotations

import html
import os
import sys
from datetime import datetime, timezone

_HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(_HERE)
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))

from diligence_service import verify_bundle  # noqa: E402
from offline_plane import load_bundle, load_payload  # noqa: E402


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def resolve_payload_value(payload: dict, origin: str):
    """coingecko:/coins/{id}.market_data.current_price.usd -> raw value."""
    path = origin.split(".market_data.", 1)[1].split(".")
    node = payload["market_data"]
    for part in path:
        node = node[part]
    return node


def linked_narrative(bundle: dict) -> str:
    text = bundle["text"]
    anchors = sorted(bundle["anchors"], key=lambda a: a["start"])
    out, pos = [], 0
    for a in anchors:
        if a["start"] < pos:
            raise ValueError(f"overlapping anchor {a['fact_id']}")
        out.append(html.escape(text[pos:a["start"]]))
        exact = text[a["start"]:a["end"]]
        if exact != a["exact"]:
            raise ValueError(f"anchor text mismatch for {a['fact_id']}")
        out.append(f'<a class="fact" href="#src-{a["fact_id"]}">'
                   f'{html.escape(exact)}</a>')
        pos = a["end"]
    out.append(html.escape(text[pos:]))
    return "".join(out)


def source_sections(bundle: dict, payload: dict) -> str:
    parts = []
    for p in bundle["provenance"]:
        fid, origin = p["fact_id"], p["origin"]
        rows = [f"<tr><th>fact</th><td>{html.escape(fid)}</td></tr>",
                f"<tr><th>report value</th><td>{p['value']} "
                f"({html.escape(p['unit'])})</td></tr>"]
        if "  <- " in origin:
            formula, inputs = origin.split("  <- ", 1)
            links = ", ".join(
                f'<a href="#src-{i.strip()}">{html.escape(i.strip())}</a>'
                for i in inputs.split(","))
            rows.append(f"<tr><th>formula</th><td>{html.escape(formula)}"
                        f"</td></tr>")
            rows.append(f"<tr><th>inputs</th><td>{links}</td></tr>")
            rows.append(f"<tr><th>origin</th><td>{html.escape(origin)}"
                        f"</td></tr>")
        elif origin.startswith("coingecko:"):
            raw = resolve_payload_value(payload, origin)
            rows.append(f"<tr><th>origin</th><td>{html.escape(origin)}"
                        f"</td></tr>")
            rows.append(f"<tr><th>payload value (retained field)</th><td>{raw}</td></tr>")
        else:
            rows.append(f"<tr><th>origin</th><td>{html.escape(origin)}"
                        f"</td></tr>")
        parts.append(f'<section class="source" id="src-{fid}">'
                     f"<h3>{html.escape(fid)}</h3><table>"
                     + "".join(rows) + "</table></section>")
    return "\n".join(parts)


def render(bundle: dict, payload: dict) -> str:
    d = bundle["decision"]
    dims = "".join(
        f"<tr><td>{html.escape(r['dimension'])}</td>"
        f"<td>{html.escape(r['state'])}</td>"
        f"<td>{html.escape(r['band'])}</td><td>{r['points']}</td>"
        f"<td>{', '.join('<a href=#src-' + e + '>' + html.escape(e) + '</a>' for e in r['evidence'])}</td>"
        f"<td>{html.escape(r['reason'])}</td></tr>"
        for r in d["intermediate_results"])
    missing = ", ".join(d["missing_facts"]) if d["missing_facts"] else "none"
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Long Tail diligence report — BONK (verifiable receipt)</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:860px;margin:2em auto;padding:0 1em;line-height:1.55}}
a.fact{{background:#fff3b0;padding:0 .15em;border-radius:3px;text-decoration:none;color:inherit}}
section.source{{border:1px solid #ccc;border-radius:6px;padding:.6em 1em;margin:.8em 0}}
table{{border-collapse:collapse}}th,td{{border:1px solid #ddd;padding:.3em .6em;text-align:left}}
.card{{border:2px solid #333;border-radius:8px;padding:1em}}
</style></head><body>
<h1>Long Tail diligence report — BONK</h1>
<p>Every highlighted number is a link. Click it to jump to the exact
CoinGecko field it came from — or, for derived figures, to the
formula over those fields. This page was rendered only after the
bundle below passed offline verification. Tamper-evident, not
tamper-proof: sealing proves the bundle was not changed after
sealing, not that it was true when sealed. The LLM writes prose
only; scores, arithmetic and publish gates are computed in code.</p>
<p style="font-size:11pt">Data powered by
<a href="https://www.coingecko.com">CoinGecko</a>
(Powered by CoinGecko · Data by Coingecko API).</p>
<section class="card">
<h2>Verdict: {html.escape(d['verdict'])} ({html.escape(d['verdict_label'])})</h2>
<p>Composite risk score <a class="fact" href="#src-risk_composite">{d['composite']}</a>
· evidence coverage <a class="fact" href="#src-coverage_pct">{d['coverage'] * 100:.1f}%</a>
· missing evidence: {html.escape(missing)}</p>
<table><tr><th>dimension</th><th>state</th><th>band</th><th>points</th><th>evidence</th><th>reason</th></tr>
{dims}</table>
<p>Rubric {html.escape(d['rubric_version'])} · decision {html.escape(d['decision_id'])}
· snapshot {html.escape(bundle['snapshot_id'][:16])}…
· bundle digest {html.escape(bundle['bundle_digest'][:16])}…</p>
</section>
<h2>Narrative (verified text, numbers linked)</h2>
<p>{linked_narrative(bundle)}</p>
<h2>Sources</h2>
{source_sections(bundle, payload)}
<h2>Receipt</h2>
<table>
<tr><th>bundle version</th><td>{html.escape(bundle['bundle_version'])}</td></tr>
<tr><th>key</th><td>{html.escape(bundle['key'])}</td></tr>
<tr><th>snapshot_id</th><td>{html.escape(bundle['snapshot_id'])}</td></tr>
<tr><th>bundle_digest</th><td>{html.escape(bundle['bundle_digest'])}</td></tr>
<tr><th>fetched</th><td>{iso(bundle['fetched_wall'])}</td></tr>
<tr><th>upstream</th><td>{iso(bundle['upstream_time'])}</td></tr>
<tr><th>offline verification</th><td>PASS (single-bundle verify_bundle ok=true at build time, no snapshot store)</td></tr>
</table>
<p>Reproduce: <code>python3 scripts/build_report.py</code> ·
Tamper test: <code>python3 scripts/tamper_repro.py</code> ·
Look up one fact: <code>python3 scripts/show_source.py price_usd</code></p>
<footer style="font-size:11pt;border-top:1px solid #ccc;margin-top:2em;padding-top:1em">
<p>Data powered by <a href="https://www.coingecko.com">CoinGecko</a>
· Powered by CoinGecko · Data by Coingecko API. Market data above
are point-in-time snapshots (see Receipt timestamps), not live
data, truncated to the fields the rubric consumes; the full
captured responses are anchored by hash in the README. Scores,
bands and verdicts are computed by this project's rubric — they
are not CoinGecko fields. On-chain data powered by CoinGecko
will apply to the planned DEX source; no on-chain data ships in
this bundle.</p>
</footer>
</body></html>
"""


def main() -> int:
    bundle = load_bundle()
    payload = load_payload("payload_bonk.json")
    # Single-bundle offline verification: the shipped bundle carries
    # its own snapshot material, so no snapshot store is seeded.
    verdict = verify_bundle(bundle)
    if not verdict["ok"]:
        print(f"REFUSED: bundle failed verification: {verdict['failures']}")
        return 1
    out = os.path.join(ROOT, "report", "report.html")
    with open(out, "w", encoding="utf-8") as f:
        f.write(render(bundle, payload))
    print(f"wrote {out} (bundle verified ok, "
          f"{len(bundle['anchors'])} linked numbers, "
          f"{len(bundle['provenance'])} source sections)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
