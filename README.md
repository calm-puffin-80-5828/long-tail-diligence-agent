# Long Tail — verifiable token diligence

**Every number in the report traces to a CoinGecko public/Demo
endpoint raw response — click it and see the field it came from;
tamper with it and the bundle refuses to render.**

Built for the CoinGecko × Superteam Long Tail hackathon (AI
Agents track). One agent, one claim: a diligence verdict whose
every figure carries a receipt a judge can open, re-derive, and
attack — offline, in about three minutes.

```mermaid
flowchart LR
    CG["CoinGecko /coins/{id}<br/>market_data (Demo)"] --> SNAP["Content-addressed<br/>snapshot"]
    SNAP --> RUBRIC["Three-state rubric<br/>scored / undefined / error"]
    RUBRIC --> EVENT["EventV1 decision record<br/>+ provenance table"]
    EVENT --> BUNDLE["Signed-shape bundle<br/>digest + anchors"]
    BUNDLE --> VERIFY["Offline verify<br/>re-derive, no LLM"]
    VERIFY --> REPORT["Clickable report<br/>number → source field"]
    VERIFY -. "tampered: 422" .-> REFUSE["Render refused"]
```

The diagram shows the trust chain; the one thing it cannot show
is that verification re-derives the verdict from the snapshot
instead of trusting the bundle's own claims.

## Verify in 3 minutes

```bash
python3 scripts/show_source.py price_usd     # where did this number come from?
python3 scripts/tamper_repro.py              # inject 3 tampers, watch all 3 get caught
python3 -m unittest discover -s tests        # full test suite
```

Then open `report/report.html` and click any highlighted number:
it jumps to the source section with the CoinGecko field path,
the raw payload value, and the formula for computed facts.

## Cold start (clean directory, no network, no API key)

Requires Python 3.11+ standard library only.

```bash
python3 scripts/build_report.py        # verify shipped bundle, render report/report.html
python3 scripts/check_links.py         # every number link resolves to a source
python3 scripts/tamper_repro.py        # 3/3 tampers caught, renders refused (422)
python3 scripts/show_source.py --list  # all traceable facts
python3 -m unittest discover -s tests  # 69 tests
```

## How it works

- **Three-state scoring.** Each risk dimension is `scored`,
  `undefined` (evidence missing — never read as zero risk), or a
  hard data error. Coverage below 50% forces
  `INSUFFICIENT_DATA`; below 75% caps the verdict at `WATCH`.
- **EventV1 receipt.** Every verdict ships a decision record
  (decision_id, rubric version, snapshot_id, per-dimension
  intermediate results, missing-fact list) plus a provenance
  table mapping each fact to its CoinGecko field path or
  derivation formula. See `examples/example_bundle.json`.
- **Reward-gated narrative.** The prose may only reference facts
  through placeholders; a pure-code reward function rejects bare
  numbers, verdict-contradicting wording, and unanchored claims.
  Below a perfect reward the narrative abstains — the verdict
  stays auditable, the prose does not publish.
- **Offline verification.** `verify_bundle` re-derives the
  decision from the content-addressed snapshot (no LLM involved),
  re-checks anchors against the fact store, and pins bundle and
  rubric versions. `POST /render` refuses unverified bundles
  with HTTP 422.

## Test evidence (measured 2026-12-05)

- `tests/test_diligence_core.py`: **42 tests, all pass**
  (rubric bands, NaN/Inf guards, coverage caps, narrative gate).
- `tests/test_diligence_service.py`: **27 tests, all pass**
  (digest stability, tamper matrix, HTTP 400/404/409/413/422,
  verify-before-render).
- `scripts/tamper_repro.py`: clean bundle verifies; all three
  tamper classes caught by name (`digest`, `narrative_anchors`,
  `rederive_decision`); tampered renders return 422.
- `scripts/check_links.py`: 16 number links, 15 source sections,
  every link resolves to a section carrying its origin.

## Endpoint tier

The pipeline reads only `GET /coins/{id}` `market_data` fields —
no Analyst-only endpoints. Full field-by-field audit with grep
proof: [`docs/endpoint-tier-audit.md`](docs/endpoint-tier-audit.md).
Bundled payloads are real responses captured 2026-12-05
(BONK upstream 2026-12-05T13:43:51Z, SOLANA
2026-12-05T13:42:52Z); nothing in `examples/` is fabricated.

## Known limitations (stated plainly)

- Verification proves bundle ↔ snapshot ↔ rubric consistency.
  Whether the snapshot itself is truthful still trusts upstream
  CoinGecko — the same boundary Rekor-style logs have.
- Bundles carry a domain-separated SHA-256 digest, not a
  signature: tamper-evident, not non-repudiable. Publisher
  identity (Sigstore-style signing) is future work.
- A rubric upgrade intentionally makes old bundles unverifiable
  (fail-closed version pinning); re-derive with the matching
  rubric version.
- The shipped narrative text is Chinese (the anchored,
  verified artifact); this README and the report chrome are
  English. Numbers, formulas, and verdict codes are
  language-independent.

## Layout

```
src/        diligence core + service (+ vendored plane modules)
examples/   real BONK/SOLANA payloads + shipped verifiable bundle
scripts/    tamper_repro · show_source · build_report · check_links
report/     report.html — clickable, source-linked
tests/      69 tests
docs/       endpoint tier audit
```
