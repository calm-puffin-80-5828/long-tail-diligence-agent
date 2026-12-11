# CoinGecko endpoint tier audit

Audit date: 2026-12-05. Scope: every CoinGecko field this package
reads, checked against the source by grep. Conclusion first:
**the pipeline reads exactly one endpoint shape —
`GET /coins/{id}` with `market_data` — and zero Analyst-only
endpoints.** A judge can reproduce everything with a free Demo key
or with the bundled offline payloads and no key at all.

## Endpoint inventory

| Endpoint | Used by | Fields read | Tier |
|---|---|---|---|
| `GET /coins/{id}` (`market_data=true`) | `src/diligence_core.py:ingest_extended`, `src/grounded_report.py:ingest_coingecko` | see field table below | Public / Demo |

No other CoinGecko endpoint is called anywhere in `src/`,
`scripts/`, or `tests/`. The live fetch used to capture the
bundled payloads was the keyless CoinGecko MCP `coins.getID`
equivalent of the same `/coins/{id}` response; the package itself
never fetches live data.

## Field table (all from `market_data` of `/coins/{id}`)

| Fact | Field path | Tier basis |
|---|---|---|
| `price_usd` | `market_data.current_price.usd` | Demo `/coins/{id}` field |
| `market_cap_usd` | `market_data.market_cap.usd` | Demo `/coins/{id}` field |
| `fdv_usd` | `market_data.fully_diluted_valuation.usd` | Demo `/coins/{id}` field |
| `volume_24h_usd` | `market_data.total_volume.usd` | Demo `/coins/{id}` field |
| `change_24h_pct` | `market_data.price_change_percentage_24h` | Demo `/coins/{id}` field |
| `change_7d_pct` | `market_data.price_change_percentage_7d` | Demo `/coins/{id}` field |
| `ath_change_pct` | `market_data.ath_change_percentage.usd` | Demo `/coins/{id}` field |
| `circulating_supply` | `market_data.circulating_supply` | Demo `/coins/{id}` field |
| `total_supply` | `market_data.total_supply` | Demo `/coins/{id}` field |
| `market_cap_rank` | `market_data.market_cap_rank` | Demo `/coins/{id}` field |
| freshness | `market_data.last_updated` | Demo `/coins/{id}` field |

Derived locally (no API call): `mcap_to_fdv`,
`volume_to_mcap`, `supply_ratio` — plain ratios of the fields
above, computed in `ingest_extended` only when both inputs exist.

## Grep proof

Analyst-only endpoint strings searched across `src/`, `scripts/`,
`tests/`, `examples/` (`*.py`, `*.json`, `*.md`):
`market_chart`, `/categories`, `/news`, `ohlc`, `x-cg-pro`,
`pro-api`, `analyst` — **0 matches** (grep exit 1, 2026-12-05).
The bundled payload JSONs are truncated excerpts of the returned
responses: they retain only the fields listed above (USD values
only) plus `last_updated`, which are exactly the fields the code
reads. The full captured responses are anchored by hash in the
README Endpoint tier section.

## Judge reproduction paths

1. **Offline (no key, no network):** `examples/payload_bonk.json`
   and `examples/payload_solana.json` are truncated excerpts of
   the real responses captured 2026-12-05 (BONK `last_updated`
   2026-12-05T13:43:51Z, SOLANA 2026-12-05T13:42:52Z). All
   scripts and tests run on these.
2. **Live with a free Demo key:** fetch
   `GET https://api.coingecko.com/api/v3/coins/{id}` with
   `market_data=true` and feed the JSON to `build_diligence` —
   same field paths, same code path. An Analyst key changes
   nothing in this pipeline; it would only matter for endpoints
   this package deliberately does not use.
