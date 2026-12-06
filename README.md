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
    EVENT --> BUNDLE["Self-contained bundle<br/>digest + anchors + snapshot material"]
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
python3 scripts/tamper_repro.py              # inject 4 tampers, watch all 4 get caught
python3 -m unittest discover -s tests        # full test suite
```

Then open `report/report.html` and click any highlighted number:
it jumps to the source section with the CoinGecko field path,
the raw payload value, and the formula for computed facts.

## Cold start (clean directory, no network, no API key)

Requires Python 3.11+ standard library only.

```bash
python3 scripts/build_report.py        # verify shipped bundle (no store), render report/report.html
python3 scripts/check_links.py         # every number link resolves to a source
python3 scripts/tamper_repro.py        # 4/4 tampers caught, renders refused (422)
python3 scripts/show_source.py --list  # all traceable facts
python3 -m unittest discover -s tests  # 97 tests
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
- **Recorded, not scripted.** The shipped narrative was written
  by a real LLM (`deepseek/deepseek-v4.1-flash-1017-free` via
  TokenRouter, 2026-12-06; first draft passed the reward gate
  at 1.0) and recorded once into
  `examples/narrative_cassette.json` (VCR-style record/replay:
  the key binds feedback + context + model + prompt version,
  a replay miss fails closed by name, tampered entries fail
  hash checks). Demo and cold-start paths replay the cassette
  deterministically — no network, no API key, no live-model
  flakiness on recording day. Verification never re-runs the
  LLM either way.
- **Offline verification.** The bundle carries its own
  verification material (`snapshot_material`: the raw payload,
  Sigstore-bundle style), so `verify_bundle(bundle)` re-derives
  the decision from the embedded content-addressed snapshot with
  no snapshot store and no LLM, re-checks anchors against the
  fact store, anchors `upstream_time` to the payload's own
  `last_updated`, and pins bundle and rubric versions. When a
  store is available the two sources cross-check; with neither,
  verification fails by name. `POST /render` refuses unverified
  bundles with HTTP 422.

## Test evidence (measured 2026-12-06)

- `tests/test_diligence_core.py`: **42 tests, all pass**
  (rubric bands, NaN/Inf guards, coverage caps, narrative gate).
- `tests/test_diligence_service.py`: **39 tests, all pass**
  (digest stability, tamper matrix, HTTP 400/404/409/413/422,
  verify-before-render, embedded-material single-bundle verify,
  store/embedded cross-check, upstream-time anchoring).
- `tests/test_narrative_cassette.py`: **16 tests, all pass**
  (key binding, record/replay roundtrip, replay-only miss
  fails closed, tampered cassette entries fail hash/key
  checks, shipped cassette builds BONK without abstaining).
- `scripts/tamper_repro.py`: shipped bundle verifies with no
  snapshot store; all four tamper classes caught by name
  (`digest`, `narrative_anchors`, `rederive_decision`,
  `snapshot_material`); tampered renders return 422.
- `scripts/check_links.py`: 16 links (12 distinct), 15 source
  sections, every link resolves to a section carrying its
  origin.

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
- In single-bundle (embedded-material) verification,
  `fetched_wall` is only skew-bounded, not anchored: local
  observation time has no offline anchor. `upstream_time` is
  anchored to the payload's own timestamp.
- A rubric upgrade intentionally makes old bundles unverifiable
  (fail-closed version pinning); re-derive with the matching
  rubric version.
- The shipped narrative text is Chinese (the anchored,
  verified artifact); this README and the report chrome are
  English. Numbers, formulas, and verdict codes are
  language-independent.
- The narrative cassette covers the shipped BONK snapshot
  only: a new token or a changed prompt misses the cassette
  and fails closed by design — recording a new cassette is an
  explicit, online step, never a silent live fallthrough.

## Layout

```
src/        diligence core + service + narrative cassette (+ vendored plane modules)
examples/   real BONK/SOLANA payloads + shipped verifiable bundle + narrative cassette
scripts/    tamper_repro · show_source · build_report · check_links
report/     report.html — clickable, source-linked
tests/      97 tests
docs/       endpoint tier audit
```
