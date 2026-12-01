# Daily chart patterns

Builds the F&O chart-pattern list that `GET /api/patterns` serves to the mobile app.

The scanner is the v1 geometric detector: W / double bottom, M / double top, head & shoulders, inverse head & shoulders, cup and handle, bull flag, bear flag. Stages are `forming`, `breakout`, and `retest`. Forming flags are omitted from the published list.

It does **not** run inside a Vercel request. The weekday SMC GitHub Action runs it as a second step and writes the result to the **private** data repo. This public repo never receives the trade levels.

## What runs where

- `scan_patterns.py` — daily bars (Upstox analytics token, yfinance `.NS` fallback) and the detectors.
- `run_patterns.py` — the Actions entry point: scan, write a local JSON, optionally publish.
- `publish_smc.py` (in `scripts/smc`) — the same GitHub Contents writer. Patterns use a different path on the same branch.
- `.github/workflows/refresh-smc-setups.yml` — the SMC step publishes first. The pattern step reuses that run's daily-bar cache and publishes second. `continue-on-error` keeps a pattern failure from failing the SMC publish. `workflow_dispatch` and `repository_dispatch` type `refresh-smc` run both.

Daily patterns do not need a fresh history pull on every intraday tick. A cache file written earlier the same day is reused. Today's in-progress bar is patched from yfinance in memory and is not written back into the shared cache.

## Secrets

No new secret. The workflow already uses:

- `UPSTOX_ANALYTICS_TOKEN` — read-only market data
- `SMC_DATA_GITHUB_TOKEN` — fine-scoped PAT, Contents read/write on `mistercap15/nse-data-mcp`

The reader on Vercel uses the same `SMC_DATA_GITHUB_TOKEN` as `/api/smc`. Optional overrides:

- `SMC_DATA_REPO=mistercap15/nse-data-mcp`
- `SMC_DATA_BRANCH=smc-data`
- `PATTERNS_DATA_PATH=data/patterns/patterns.json`

Never commit the token, never put it in `next.config.js` `env`, and never log it.

## Local run

```bash
python scripts/patterns/scan_patterns.py --symbols HAVELLS
python scripts/patterns/scan_patterns.py --offline
python scripts/patterns/test_scan_patterns.py
SMC_DATA_DIR=/tmp/smc-cache python scripts/patterns/run_patterns.py
```

`--publish` is what Actions uses. It requires `SMC_DATA_GITHUB_TOKEN`.

## `GET /api/patterns`

PIN-gated like `/api/smc` (session cookie or `Authorization: Bearer`). In-memory cache is 60 seconds. `Cache-Control: private, max-age=30`.

```
GET /api/patterns
GET /api/patterns?stage=retest
GET /api/patterns?direction=long
GET /api/patterns?stage=retest&direction=long
```

`stage` is `forming`, `breakout`, or `retest`. `direction` is `long` or `short`. Matching is exact and case-insensitive. With no query, the body is the published snapshot plus `stale`, `cached`, and `reason`. With a query, `hits` is filtered, `n_hits` is the filtered length, and `n_hits_total` is the published count.

Each hit:

```json
{
  "symbol": "HAVELLS",
  "pattern": "W / double bottom",
  "direction": "long",
  "stage": "retest",
  "neckline": 1138.7,
  "target": 1270.25,
  "invalidation": 994.34,
  "last_close": 1121.0,
  "rr": 1.18,
  "start": "2026-09-30",
  "end": "2026-10-27",
  "quality": 83.1,
  "notes": "bottoms 1015.1 / 999.2 (1.6% apart); height 13.1%; breakout 2026-11-09",
  "breakout_date": "2026-11-09",
  "data_source": "upstox+yf",
  "points": { "kind": "W", "a": [248, 1015.1], "b": [265, 999.2], "neck_i": 259, "neck": 1138.7, "target": 1270.25, "inv": 994.34 }
}
```

`rr` is reward:risk from `last_close` to `target` versus `invalidation` (long: `(target - last_close) / (last_close - invalidation)`). `points` indexes into the scanned window (last ~292 sessions), not the full history. `generated` is an IST timestamp with a `+05:30` offset.

Top-level fields: `asof`, `session_in_progress`, `generated`, `universe`, `n_hits`, `runtime_s`, `stale_after_min`, `filters`, `hits`, `sources`, `rejected_n`, `publish_note`, and from the API `stale`, `cached`, `reason`. An empty read still returns `hits: []` and a `reason`. It does not throw.
