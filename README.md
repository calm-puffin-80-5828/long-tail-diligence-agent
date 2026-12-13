# Long Tail — verifiable token diligence

**An AI token-diligence agent on CoinGecko data — every number
traces to a hashed source snapshot, and any tampering with the
report is detectable.**

> Long Tail doesn't claim to detect wash trading; it makes every
> claim in a diligence report auditable, reproducible, and
> tamper-evident. If upstream data is itself manipulated, the
> snapshot faithfully records what CoinGecko said — what Long
> Tail guarantees is that the report you read is exactly the
> report the evidence supports, and any later edit is caught.

**Every figure in the report is either a CoinGecko Demo field
shown with its exact field path, or a value derived in code from
such fields with its formula shown. Edit the evidence and the
bundle refuses to render. Tamper-evident, not tamper-proof:
sealing proves the bundle was not changed after sealing, not
that it was true when sealed — a complete re-forge (new payload,
every hash recomputed) yields a self-consistent bundle, and is
detectable only against an external anchor: the CI-attested
release zip hash (signed provenance in the transparency log),
or a snapshot store (see Trust model).**

Built for the CoinGecko × Superteam Long Tail hackathon (AI
Agents track). One agent, one claim: a diligence verdict whose
every figure carries a receipt — a source field path, or a
derivation formula over source fields — that a judge can open,
re-derive, and attack. The two shipped cases show the evidence
gate working in both directions:

| Case | Coverage | Dimensions scored | Verdict |
|---|---|---|---|
| BONK (`examples/example_bundle.json`) | 1.00 (12/12 weighted points) | 5 of 5 | **CAUTION**, composite 35.83 |
| NFTPunk.Finance (`examples/example_bundle_longtail.json`) | 0.33 (4/12 weighted points) | 2 of 5 | **INSUFFICIENT_DATA**, extreme flag set |

Coverage is weighted (liquidity 3, dilution 3, volatility 2,
size 2, drawdown 2; total 12), so the long-tail case's 0.3333
is the scored weight (volatility 2 + drawdown 2) over 12.
BONK has full coverage (`missing_facts: []`), so the rubric
scores it: composite 35.83, verdict **CAUTION** (rule R4: a
single severe dimension — drawdown 90, −97.14% from ATH — caps
the verdict). NFTPunk.Finance (zero market cap, zero 24h
volume, no rank) falls below the 0.5 coverage gate, so rule R1
fires first and **no risk verdict is issued**: the verdict
headline reports the coverage (33.33%), not a score. The
scored dimensions alone would average 65.0; that number is
recorded in the decision record for audit, but it does not
drive a verdict the evidence cannot support. Refusing is the
feature, and it refuses loudly: `extreme_scored: true` is set
because a scored dimension is severe (drawdown 90, −98.95%
from ATH; volatility 40, |7d| 17.68%), so the one finding the
evidence does support still surfaces instead of being averaged
away. The three undefined dimensions name their missing
evidence — liquidity (missing `volume_24h_usd` or
`market_cap_usd`, here both zero), dilution (the mcap/FDV
ratio is undefined at zero market cap), size
(missing or zero `market_cap_usd`) — and the decision record
lists `missing_facts: ["change_24h_pct", "market_cap_rank"]`.
Same rubric, same code path: complete evidence earns a score,
incomplete evidence earns a named refusal. Both bundles ship
in `examples/` and re-derive offline (see Verify below).

[Attack it in your browser](https://calm-puffin-80-5828.github.io/long-tail-diligence-agent/)
· [Watch the demo video (79.8s, English subtitles)](https://github.com/calm-puffin-80-5828/long-tail-diligence-agent/releases/download/v6.2-submission/long-tail-verifiable-token-diligence.mp4)
<!-- VIDEO-LINK-PLACEHOLDER: replace the GitHub Release video link above with the YouTube/Loom/X link once uploaded (listing requires YouTube/Loom/X hosting). -->
· [Watch the terminal evidence](demo/tamper.gif) ·
[Verify the release artifact](#3-verify-the-artifacts-origin-cryptographically)

![BONK diligence report: CAUTION verdict, every figure linked to its source field or derivation](demo/report.png)

**Why.** Long-tail token diligence is where LLM agents do the most
damage: fields are missing, liquidity is fictional, and a fluent
model will happily invent the numbers that fill the gaps. This
agent inverts the trust split — the LLM writes prose only;
scores, arithmetic and publish gates are computed in code.
The model's prose must cite evidence through placeholders: a
pure-code reward function rejects bare numbers, malformed or
unclosed placeholders, and verdict-contradicting wording (the
`narrative_reward` and abstention tests in
`tests/test_diligence_core.py`), and below a perfect reward
the narrative abstains and only the auditable verdict ships.
Intended users: listing-review and
risk teams screening long-tail tokens, and funds doing first-pass
diligence who need every figure to survive an audit.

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
is that verification never trusts the bundle's recorded verdict —
it recomputes it from the embedded payload material and compares.

## Verify in about 5 minutes

```bash
git clone https://github.com/calm-puffin-80-5828/long-tail-diligence-agent
cd long-tail-diligence-agent
python3 --version        # >= 3.11, standard library only
python3 scripts/show_source.py price_usd
# -> price_usd = $0.00000166  (coingecko:/coins/{id}.market_data.current_price.usd)
python3 scripts/tamper_repro.py
# -> RESULT: PASS - clean bundle verifies, 4/4 tampers caught, tampered renders refused with 422
python3 -m unittest discover -s tests
# -> Ran 122 tests ... OK
python3 scripts/build_report.py   # re-render report/report.html from the verified bundle
```

Then open `report/report.html` and click any highlighted number:
it jumps to the source section with the CoinGecko field path,
the payload value, and the formula for computed facts.
Everything above runs offline with no API key. Optional paths
that need a network are marked as such below.

**Try the HTTP gate yourself** (verified bundle → 200, tampered → 422):

```bash
python3 scripts/serve.py 8790 &
curl -s -X POST http://127.0.0.1:8790/render -H 'Content-Type: application/json' \
  -d "{\"bundle\": $(cat examples/example_bundle.json)}" -o /dev/null -w '%{http_code}\n'
# -> 200
```

## Three more ways to check us (no trust required)

**1. Attack it in your browser.** The GitHub Pages site
([calm-puffin-80-5828.github.io/long-tail-diligence-agent](https://calm-puffin-80-5828.github.io/long-tail-diligence-agent/), built by
`.github/workflows/pages.yml`) runs the same verifier that ships in
`src/` — extracted mechanically by `demo/build_interactive.py` and
agreement-tested against the core — entirely client-side
(Pyodide/WASM). Pick a tamper class, forge a price, toggle rehash: without
rehash the digest check refuses; with rehash the refusal moves
to the deeper check that still binds (anchors, re-derived
verdict, or snapshot material) — each refusal names its check.
A *complete* re-forge (new payload, all hashes recomputed) is
the one case single-bundle verification cannot catch; see the
Trust model table. Regenerate locally: `marimo export html-wasm
demo/interactive.py -o _site/index.html --mode run` (first load
fetches Pyodide from CDN).

**2. Watch the terminal evidence.** `demo/tamper.gif` shows the
source lookup and the 4-tamper refusal run. It is regenerated
deterministically from `demo/tamper.tape` (`vhs demo/tamper.tape`);
`demo/tamper.cast` is the same run as copyable text
(`asciinema play demo/tamper.cast`).

**3. Verify the artifact's origin cryptographically.** CI builds
`dist/long-tail-evidence.zip` (deterministic: sorted entries,
fixed timestamps, stored uncompressed so bytes do not depend on
a zlib version — rebuild with `python3 scripts/build_artifact.py`
and compare sha256), gates on the full test suite plus
`tamper_repro.py`, and attests it with GitHub Artifact
Attestations. The release zip carries that CI provenance;
individual bundles carry a tamper-evident digest, not a
signature. Expected sha256 of the shipped zip:
`787bff3a03e713a3c20b2f807602b459c38470367b39cbe6d4d5f7a4973a4b19`.
Verify the downloaded artifact came from this repo's CI at a
specific commit (needs the `gh` CLI, logged in; network
required):

```bash
gh attestation verify long-tail-evidence.zip \
    --repo calm-puffin-80-5828/long-tail-diligence-agent
```

`demo/sealed-acceptance.json` is the sealed acceptance record of
the shipped state (122 tests, 4/4 tampers, artifact sha256).
Check it against the live tree with
`python3 scripts/check_readme_facts.py`, which asserts every
number quoted in this README against the sealed record and the
test suite.

## Trust model

Three layers, each stating what it proves and what it does
not. Nothing in a lower layer repairs a failure in a higher
one: integrity cannot make a false snapshot true, and
provenance cannot make wrong upstream data right.

| Layer | Status | Proves | Does not prove |
|---|---|---|---|
| **Integrity** — bundle digest (domain-separated SHA-256), `narrative_anchors`, `rederive_decision`, `snapshot_material` hash | implemented | The bundle is internally consistent and unchanged since sealing: the verdict recomputes from the embedded payload under the pinned rubric, every narrative number matches its anchored fact, and the embedded snapshot hashes to `snapshot_id` | That the payload was true when sealed, or who sealed it. A complete re-forge (new payload, every hash recomputed, verdict re-derived, anchors rewritten) is self-consistent and passes single-bundle verification — tamper-evident, not tamper-proof |
| **Provenance** — CI-built deterministic release zip + GitHub Artifact Attestations; `FREEZE.json` digest anchored by committing it to the public repo | implemented for the release artifact; per-bundle publisher signing planned | The release zip (`dist/long-tail-evidence.zip`, sha256 `787bff3a03e713a3c20b2f807602b459c38470367b39cbe6d4d5f7a4973a4b19`) was built by this repo's CI at a specific commit, with signed provenance in the transparency log — so a re-forged bundle is detectable by comparison against the attested zip. The freeze manifest likewise detects any post-freeze edit to this tree | That an individual bundle handed to you outside the release came from us: bundles carry a digest, not a signature, so there is no per-bundle non-repudiation yet (Sigstore-style bundle signing is future work, see Known limitations) |
| **Source** — content-addressed CoinGecko snapshot + per-fact provenance (field path or derivation formula) + `upstream_time` consistency check | implemented for capture fidelity; a second independent source is planned | Exactly what upstream CoinGecko said at capture time for every field the rubric consumed (BONK 2026-12-05T13:43:51Z, SOLANA 2026-12-05T13:42:52Z, NFTPunk.Finance 2026-12-07T05:24:36Z): the shipped snapshot material is truncated to those fields (USD only) and hashes to the bundle's `snapshot_id`, the full captured responses are anchored by their pre-truncation snapshot hashes (see Endpoint tier), and every fact the rubric consumed re-derives from that one snapshot | That CoinGecko's data itself is correct, complete, or fresh beyond the capture instant; `fetched_wall` is only skew-bounded offline. Wrong inputs stay wrong — the snapshot records them faithfully, it cannot repair them. DEX/on-chain liquidity as a second snapshot source under the same provenance rules is the planned extension (see Endpoint tier) |

The attack-by-attack view of the integrity layer:

| Attack | Caught by | Not caught when |
|---|---|---|
| Edit any field, hashes untouched | `digest` | — |
| Edit a number in the narrative | `narrative_anchors` | — |
| Edit the verdict | `rederive_decision` | — |
| Edit the embedded payload material, hashes untouched | `snapshot_material` | — |
| Complete re-forge (new payload, every hash recomputed, verdict re-derived, anchors rewritten) | comparison against the CI-attested release zip sha256, or cross-check against a snapshot store | single-bundle offline verification alone cannot catch it — by design it proves self-consistency, not origin |
| CoinGecko upstream data itself is wrong | — | outside this project's boundary; the snapshot faithfully records what upstream said |

Core verification (bundle ↔ snapshot ↔ rubric ↔ anchors) runs
fully offline. The browser demo fetches Pyodide from a CDN on
first load, and `gh attestation verify` needs network + login;
both are optional paths.

## How it works

- **Three-state scoring.** Each risk dimension is `scored`,
  `undefined` (evidence missing — never read as zero risk), or a
  hard data error. Coverage is scored-dimension weight over
  total weight (3+3+2+2+2 = 12); a composite over the scored
  dimensions is still recorded for audit, but coverage gates
  only limit how *favorable* a verdict can be — they never
  hide a scored finding. Below 50%
  coverage the verdict is `INSUFFICIENT_DATA` (rule R1 fires
  before any composite rule, so the recorded composite cannot
  drive the verdict) — and if a scored
  dimension is severe, an extreme flag is set so the finding
  still surfaces in the header. Below 75%, a composite-driven
  `HIGH_RISK` is capped at `CAUTION`, but a severe dimension
  keeps `HIGH_RISK` regardless of coverage. Any coverage below
  100% caps a healthy verdict at `WATCH`.
- **EventV1 receipt.** Every verdict ships a decision record
  (decision_id, rubric version, snapshot_id, per-dimension
  intermediate results, missing-fact list) plus a provenance
  table mapping each fact to its CoinGecko field path or
  derivation formula. Current versions: rubric
  `longtail-rubric-1.2.0`, bundle `longtail-bundle-1`. See
  `examples/example_bundle.json`.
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
  hash checks). The shipped narrative was re-tested under the
  post-review gate (rubric 1.2.0) and still passes at 1.0.
  Demo and cold-start paths replay the cassette
  deterministically — no network, no API key, no live-model
  flakiness on recording day. Verification never re-runs the
  LLM either way. Three bundles ship: BONK (CAUTION),
  `examples/example_bundle_solana.json` (WATCH), and
  `examples/example_bundle_longtail.json` — NFTPunk.Finance,
  captured 2026-12-08, whose missing fields drive three
  dimensions undefined and the verdict to INSUFFICIENT_DATA
  with the extreme flag set.
- **Offline verification.** The bundle carries its own
  verification material (`snapshot_material`: the captured
  payload truncated to the fields the rubric consumes, USD only,
  Sigstore-bundle style), so `verify_bundle(bundle)` re-derives
  the decision from the embedded content-addressed snapshot with
  no snapshot store and no LLM, re-checks anchors against the
  fact store, checks `upstream_time` for consistency with the payload's own
  `last_updated` (a consistency constraint, not an external
  anchor), and pins bundle and rubric versions. When a
  store is available the two sources cross-check; with neither,
  verification fails by name. `POST /render` refuses unverified
  bundles with HTTP 422.

## Test evidence (measured 2026-12-08)

- `tests/test_diligence_core.py`: **53 tests, all pass**
  (rubric bands, NaN/Inf/overflow guards, coverage caps,
  narrative gate). Six of them (`TestV62OpusReReview`) are
  regression tests for two severe defects found by an
  adversarial model review on 2026-12-08 — a negation check
  that falsely exempted band assertions, and a coverage rule
  that silently downgraded severe findings; both were
  reproduced locally, fixed, and pinned by tests before the
  rubric moved to `longtail-rubric-1.2.0`.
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
- `scripts/check_links.py`: 20 links (14 distinct), 15 source
  sections, every link resolves to a section carrying its
  origin. The 15 sections cover every provenance fact in the
  bundle; the narrative links 14 of them (the remaining
  section is a derived fact cited only through its inputs).
- `tests/test_demo_rehearsal.py`: **14 tests, all pass**
  (median/p95/MAD-outlier statistics, FLAKY/BROKEN/
  NONDETERMINISTIC/OVER_BUDGET/PREPARE_FAILED classification,
  real-subprocess gate).
- `scripts/demo_rehearsal.py`: cold + warmup + 5 measured runs
  per demo step, each in a fresh tree copy; all four steps PASS
  (medians 0.26s/0.06s/1.03s/0.18s, estimated demo wall time
  1.53s). The rehearsal caught one real variance source on its
  first run: `tamper_repro` builds a fresh bundle whose digest
  binds the build timestamp, so the printed digest varies by
  design — the gate now normalizes only that hex and pins
  determinism to the shipped bundle bytes.
- `scripts/freeze_manifest.py`: the submission freeze gate.
  `make` measures evidence live (the test suite must pass and
  the shipped bundle must verify offline, or it refuses to
  seal) and writes `FREEZE.json` pinning every file's sha256,
  the declared exclusions (bytecode caches, the runtime record
  DB), and the freeze-time evidence. `verify` replays
  in-toto-style queue semantics: each file must match its
  pinned hash or a declared exclusion — drifted, missing, and
  unaccounted extra files all fail by name, as does an expired
  freeze. Any post-freeze edit is therefore detectable before
  submission, not after.

## CoinGecko usage

One endpoint, by design: **`GET /coins/{id}`** (Demo tier),
`market_data` only. Every fact the rubric consumes re-derives
from that single response, so the evidence boundary stays
auditable end to end. Fields consumed (exact paths, as recorded
in each bundle's provenance table; ingest code in
`src/diligence_core.py`):

- `market_data.current_price.usd` (required)
- `market_data.market_cap.usd`
- `market_data.fully_diluted_valuation.usd`
- `market_data.total_volume.usd`
- `market_data.price_change_percentage_24h`
- `market_data.price_change_percentage_7d`
- `market_data.ath_change_percentage.usd`
- `market_data.circulating_supply`, `market_data.total_supply`
- `market_data.market_cap_rank`, plus `last_updated`

Optional fields that are missing drive their dimension
`undefined`, never zero — see the NFTPunk.Finance case.

**Snapshot mechanism.** At capture time the full response is
hashed into a content-addressed snapshot
(`snapshot_id_for(key, "price", payload)`, key
`coingecko:/coins/{id}`; `src/snapshot_plane.py`). The shipped
bundle embeds the payload truncated to the consumed fields
(USD only) as `snapshot_material`, which hashes to the
bundle's `snapshot_id`; the pre-truncation full-response hash
is published in Endpoint tier below, so anyone holding a full
response can hash-check it against the sealed capture.
Verification re-derives every fact from the embedded material
offline — no CoinGecko call, no API key. Scores, bands and
verdicts are computed by this project's rubric; they are not
CoinGecko fields. **Data powered by
[CoinGecko](https://www.coingecko.com).**

**Solana usage.** Long Tail is diligence tooling for Solana
long-tail tokens: the shipped cases are Solana-ecosystem
assets (BONK, SOLANA, NFTPunk.Finance) captured from
CoinGecko, the rubric is designed for sparse-data Solana
tokens where fields go missing, and the agent's operating
wallet is a Solana wallet. On-chain DEX liquidity as a second
snapshot source under the same provenance rules is the planned
extension (see Endpoint tier); no on-chain data ships in the
current bundles, and this README does not claim otherwise.

## Who does what: LLM vs deterministic code

The trust split is the product. **Deterministic code** owns
everything a judge must be able to re-derive: fact ingestion
from the snapshot, the five-dimension rubric, coverage gating,
composite arithmetic, verdict rules, bundle sealing, and
offline verification (`src/diligence_core.py`,
`src/diligence_service.py`). Same snapshot in, same verdict
out, byte for byte — verification never calls a model.

**The LLM** owns prose only: it drafts the narrative that
explains a verdict the code already reached. It cannot invent
figures: the narrative may reference facts only through
placeholders bound to the fact store, and a pure-code reward
function (`narrative_reward` in `src/diligence_core.py`)
rejects bare numbers, malformed or unclosed placeholders, and
verdict-contradicting wording. Below a perfect reward the
narrative abstains and only the auditable verdict ships. That
is why the LLM's output is itself verifiable: every number in
the prose resolves to an anchored fact, and
`narrative_anchors` is one of the four tamper checks — edit a
number in the narrative and verification refuses by name. The
shipped narrative was recorded once from a real model into a
hash-checked cassette (`examples/narrative_cassette.json`) and
replays deterministically; see "Recorded, not scripted" below.

## Endpoint tier

The pipeline reads only `GET /coins/{id}` `market_data` fields —
no Analyst-only endpoints. Full field-by-field audit with grep
proof: [`docs/endpoint-tier-audit.md`](docs/endpoint-tier-audit.md).
Bundled payloads are excerpts of real responses captured
2026-12-05 (BONK upstream 2026-12-05T13:43:51Z, SOLANA
2026-12-05T13:42:52Z) and 2026-12-08 (NFTPunk.Finance upstream
2026-12-07T05:24:36Z); nothing in `examples/` is fabricated.
Bundled payloads are point-in-time snapshots, not live data.
To keep this public repository a research artifact rather than
a reusable data feed, the shipped payload material is truncated
to the fields the rubric actually consumes (USD values only,
plus `last_updated`): the 63-currency expansions, ATH/ATL
blocks, description/link/ticker metadata and every other field
were removed, and each bundle was re-sealed over the truncated
material (verdict, composite, coverage and provenance are
unchanged; only `snapshot_id`, `decision_id` and
`bundle_digest` moved). The full captured responses are
anchored by their pre-truncation snapshot hashes —
`snapshot_id_for(key, "price", full_payload)` =
BONK `591cdb893ca9c56bb3e8f985ac3bab854f2c553bd822e3a7ccebe2c2abdfd6df`,
SOLANA `bd6f5f7dd3ece4eac45902ee77b22a61a3596532273fdbe5c68e69f9820e2b43`,
NFTPunk.Finance `3cdb04710afb5fea0108e1871454d3eb97b8f5dd4a95c0c4f6cddec127634df9` —
so anyone holding a full response can hash-check it against
the capture this project sealed from.
One endpoint is a deliberate constraint, not a shortcut: every
fact the rubric consumes must be re-derivable from a single
content-addressed snapshot, so the evidence boundary stays
auditable end to end. DEX/on-chain liquidity is the natural
next source and would enter as additional snapshot facts under
the same provenance rules.

**Data powered by [CoinGecko](https://www.coingecko.com)**
(Powered by CoinGecko · Data by Coingecko API). Scores, bands
and verdicts in this project are computed by its own rubric —
they are not CoinGecko fields. On-chain data powered by
CoinGecko will apply to the planned DEX source; no on-chain
data ships in the current bundles.

## Known limitations (stated plainly)

- Long Tail doesn't claim to detect wash trading; it makes
  every claim in a diligence report auditable, reproducible,
  and tamper-evident. Manipulated upstream data is recorded
  faithfully, not detected.
- BONK used as a reference; rubric is designed for long-tail
  tokens with sparse data (the NFTPunk.Finance bundle shows
  the sparse-data path).
- The demo video's presenter is an AI-generated persona with
  a cloned voice, disclosed here rather than discovered: the
  product claim is about evidence, and the presenter is
  presentation, not evidence.

- Verification proves bundle ↔ snapshot ↔ rubric consistency.
  Whether the snapshot itself is truthful still trusts upstream
  CoinGecko; no downstream check can repair wrong inputs.
- Bundles carry a domain-separated SHA-256 digest, not a
  signature: tamper-evident, not non-repudiable. Publisher
  identity (Sigstore-style signing) is future work.
- In single-bundle (embedded-material) verification,
  `fetched_wall` is only skew-bounded, not anchored: local
  observation time has no offline anchor. `upstream_time` is
  checked for consistency with the payload's own timestamp.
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
examples/   truncated BONK/SOLANA/NFTPunk payload excerpts + three verifiable bundles + narrative cassettes
scripts/    tamper_repro · show_source · build_report · check_links · demo_rehearsal · serve · check_readme_facts · freeze_manifest
report/     report.html — clickable, source-linked
tests/      122 tests
docs/       endpoint tier audit
```
