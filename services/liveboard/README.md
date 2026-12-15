# services/liveboard — Live Board API

FastAPI service on the droplet `nse-order-block` (127.0.0.1:8088), served over HTTPS by Caddy at
`https://168-144-220-111.sslip.io`. Contract: see `API.md`.

## Layout on the droplet
- `/opt/liveboard/liveboard/` — this package
- `/opt/liveboard/data/sectors.json`, `/opt/liveboard/data/replay/<date>/replay.json`
- `/opt/liveboard/.venv` — Python venv
- `/etc/liveboard/env` — optional. Production runs open, with `LIVEBOARD_KEY` unset. Set `LIVEBOARD_KEY` (mode 600, owner dalal) only to require the `X-Board-Key` header. Never commit a real key.
- `/etc/systemd/system/liveboard.service` — always on, `Restart=always`, `MemoryMax=400M`
- `/etc/caddy/Caddyfile` — TLS + reverse proxy (SSE unbuffered, compression skips `/api/stream`)

Reads the recorder output (read-only):
- `/opt/livefeed/live/state.json` — latest per-symbol state, written every ~3 s
- `/opt/livefeed/live/bars_1m_<session>.jsonl` — one line per completed minute
- `/opt/livefeed/universe.json`, `/opt/livefeed/adr.json` (ADR + previous futures OI)
- `/opt/livefeed/prev_ohlc.json` — previous trading day's cash OHLC (PDH/PDL). The morning refresh writes it from the daily candles it just downloaded (`cache/daily/<SYM>_eq.json` is the same history). `fetch-prev-ohlc --session YYYY-MM-DD` does that download now. `write-prev-ohlc` only reads a cache that already exists.

## Zones
`GET /api/zones/{sym}` and `GET /api/zones/board` (see `API.md`). Cash 5-minute order blocks (candle body), fair value gaps, liquidity and BOS/CHoCH. `GET /api/signals` and `GET /api/actions` share the confirm-v1 paper-test rule (one idea per stock per side, entry on the next candle's open after a close back out of the zone, no fill from 11:30). Outcomes for today are written to `data/papertest/<session>.json` (not in git). A replay of a session before today does not rewrite that file or `data/signals/<session>.json`. `GET /api/papertest` is the running scorecard. `GET /api/edge` is a read-only report of fill paths and zone-quality tags; it does not modify those files. Backfill a session with `python backfill_papertest.py`. If the files already exist they are copied into `data/papertest/snapshots/` and `data/signals/snapshots/` first. A repeat poll of the same minute is served from memory. No new Python packages for the service. Tests and the chart script need the dev file:

```bash
pip install -r requirements-dev.txt
python -m pytest
```

## Replay data
`fetch_replay_candles.py <date>` downloads Upstox 1-min intraday candles (token from env,
never printed); `build_replay.py <date>` builds `replay/<date>/replay.json`.

## Redeploy
Copy `liveboard/` and `data/` to `/opt/liveboard/`, then `systemctl restart liveboard`.
