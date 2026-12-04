# Live Board API — contract (v1)

Read-only API that serves the intraday strength board for the 218 NSE F&O stocks.
Analysis data only; nothing places orders.

- **Base URL:** `https://168-144-220-111.sslip.io`
- **Auth:** optional. Production (`https://168-144-220-111.sslip.io`) runs open:
  `LIVEBOARD_KEY` is unset, so no header is required. If `LIVEBOARD_KEY` is set,
  every endpoint except `/api/health` needs `X-Board-Key: <key>`
  (or `Authorization: Bearer <key>`). Missing or wrong key → `401 {"error":"unauthorized"}`.
  A configured key lives on the droplet in `/etc/liveboard/env` (mode 600). It is not in this repo.
- **Compression:** responses are gzip/zstd when the client sends `Accept-Encoding`.
- **CORS:** `Access-Control-Allow-Origin: *`, methods `GET, OPTIONS`, header `x-board-key` allowed.
- **Times:** all timestamps are IST (`+05:30`). Minute labels are `HH:MM`, 24 h.

## Data modes

| `mode`   | Meaning |
|----------|---------|
| `live`   | Built from the recorder's live files (`/opt/livefeed/live/state.json`, rewritten every ~3 s, and `bars_1m_<date>.jsonl`, one line per completed minute). |
| `replay` | Built from a stored session (`data/replay/<date>/replay.json`, Upstox 1-minute candles). Used for weekend/demo. |

Default (no `replay` param): today's live session if the recorder has written it, otherwise the
newest completed session available (the recorder's last live state or the newest replay).
Right now that is **Fri 2026-12-04**, served as `mode: "replay"`, `market_state: "closed"`.

`market_state`: `pre_open` (09:00–09:15), `open` (09:15–15:30, weekdays), `closed` (otherwise,
weekends, NSE holidays). Replay is always `closed`.

### Replay / demo parameters (all endpoints except health)

- `replay=YYYY-MM-DD` — serve that stored session. Available: `2026-12-04`.
- `t=HH:MM` (or `HHMM`) — the board as of the close of that minute (09:15 … 15:29). Before 09:15 → 09:15; after 15:29 → 15:29.

Example: `/api/board?replay=2026-12-04&t=11:30`

## Endpoints

### `GET /api/health` (no auth)
```json
{"ok": true, "time": "2026-12-04T22:40:17+05:30", "market_state": "closed",
 "live_state_present": false, "live_state_asof": null, "recorder_state": null,
 "recorder_connected": null, "replays": ["2026-12-04"], "default_replay": "2026-12-04",
 "auth_configured": false}
```
`auth_configured` is false while the board is open. It is true only when `LIVEBOARD_KEY` is set.

### `GET /api/board`
The ranked board: top 3 picks and top 20 per side.

```json
{
  "asof": "2026-12-04T15:29:00+05:30",
  "session": "2026-12-04",
  "mode": "replay",
  "market_state": "closed",
  "replay_time": "15:29",
  "indices": {
    "nifty":     {"ltp": 25698.9,  "prev_close": 25648.5, "change": 50.4,   "change_pct": 0.197},
    "banknifty": {"ltp": 64118.75, "prev_close": 63275.7, "change": 843.05, "change_pct": 1.332}
  },
  "counts": {"universe": 218, "ranked": 130, "bullish": 20, "bearish": 20, "choppy": 88, "skipped": 0},
  "picks": {
    "bullish": [ {row rank 1}, {row rank 2}, {row rank 3} ],
    "bearish": [ {row rank 1}, {row rank 2}, {row rank 3} ]
  },
  "bullish": [ ...up to 20 rows, rank 1 = strongest ],
  "bearish": [ ...up to 20 rows, rank 1 = weakest ],
  "choppy_count": 88
}
```

Row (real values, Fri 4 Dec close):
```json
{"symbol": "BANKBARODA", "sector": "Banking", "ltp": 289.0, "open": 276.8, "prev_close": 276.85,
 "change_pct": 4.408, "day_change_pct": 4.389, "strength": 2.111, "efficiency": 0.697, "choppy": false,
 "day_high": 290.4, "day_low": 272.9, "vwap": 283.41, "vwap_pos": "above",
 "oi": 102026925, "prev_oi": 100108125.0, "oi_chg": 1918800.0, "oi_chg_pct": 1.92,
 "oi_tag": "long buildup", "fut_ltp": 291.55, "fut_premium": 2.55, "rank": 1}
```

Row fields:

| field | meaning |
|---|---|
| `symbol` | NSE symbol |
| `sector` | sector label (all 218 mapped) |
| `ltp` | cash last price |
| `open` | day open (cash) |
| `prev_close` | previous session close (cash) |
| `change_pct` | (ltp − open) / open × 100 — intraday move from open (same basis as the recorder board) |
| `day_change_pct` | (ltp − prev_close) / prev_close × 100 |
| `strength` | (ltp − open) / ADR(50-day average daily range). Ranking key. |
| `efficiency` | \|ltp − open\| / (day high − day low) |
| `choppy` | true if efficiency < 0.40 (hidden from the ranked lists) |
| `day_high`, `day_low` | day range so far |
| `vwap` | live: exchange average traded price (`atp`); replay: cumulative typical-price VWAP from 1-min candles |
| `vwap_pos` | `above` / `below` / `at` / null |
| `oi`, `prev_oi` | current-month futures open interest now, and at the previous session |
| `oi_chg`, `oi_chg_pct` | oi − prev_oi, and % |
| `oi_tag` | `long buildup` (price↑ OI↑), `short buildup` (price↓ OI↑), `short covering` (price↑ OI↓), `long unwinding` (price↓ OI↓), `neutral`, or null. Price direction = vs day open. |
| `fut_ltp` | current-month futures last price |
| `fut_premium` | fut_ltp − ltp |
| `rank` | 1-based position within its side |

`indices.nifty` / `indices.banknifty` can be null if the recorder has no index ticks yet.
Index `change` is vs previous close.

Ranking rules: strength = (LTP − day open) / 50-day ADR. Chop filter removes names with
efficiency < 0.40. Bullish = ranked names with strength > 0, top 20 by strength desc.
Bearish = ranked names with strength < 0, top 20 by strength asc. Picks = first 3 of each side.
Friday 4 Dec close: bull BANKBARODA, BANKINDIA, PETRONET, RBLBANK, HCLTECH; bear KAYNES,
ULTRACEMCO, CUB, SHREECEM, TRENT (matches the recorder's 15:30 board).

### `GET /api/board/flow`
Data for the funnel animation: each stock's intraday path, and which made the top 20.

Extra param: `step=N` (1–15, default 1) keeps every N-th minute (last minute always kept).

```json
{
  "asof": "2026-12-04T15:29:00+05:30",
  "session": "2026-12-04",
  "mode": "replay",
  "market_state": "closed",
  "unit": "pct_from_open",
  "step_minutes": 1,
  "minutes": ["09:15", "09:16", "...", "15:29"],
  "funnel": {"universe": 218, "shortlist": 40},
  "series": [
    {"s": "KAYNES", "p": [-2.49, -2.88, -3.05, "..."], "side": "bearish", "top20": true, "choppy": false, "strength": -1.667}
  ]
}
```
- `series[].p[i]` aligns with `minutes[i]`: % change from day open at that minute (forward-filled if a minute had no trade; null before the first trade).
- `side`: `bullish`, `bearish` (in that side's top 20) or null. `top20` = side != null.
- Size for a full day, 218 symbols × 375 minutes: ~480 KB raw, **~103 KB gzipped** (step=2 ≈ 61 KB gz).

### `GET /api/symbol/{sym}`
Stock detail (case-insensitive). 404 if unknown.
```json
{
  "symbol": "KAYNES", "sector": "Electronics",
  "asof": "2026-12-04T12:30:00+05:30", "session": "2026-12-04", "mode": "replay",
  "market_state": "closed", "replay_time": "12:30",
  "quote": { ...same row shape as /api/board... },
  "board_side": "bearish", "board_rank": 1,
  "vwap": 2802.72, "day_high": 2951.0, "day_low": 2760.0, "day_open": 2942.6, "prev_close": 2940.0,
  "oi": 4356600, "prev_oi": 4189950.0, "oi_chg": 166650.0,
  "fut_ltp": 2707.7, "fut_premium": -54.4,
  "candles_5m": [
    {"t": "09:15", "o": 2942.6, "h": 2951.0, "l": 2837.0, "c": 2846.4, "v": 182569, "oi": 3971400}
  ],
  "tradingview": "https://www.tradingview.com/chart/?symbol=NSE:KAYNES&interval=5"
}
```
`candles_5m`: cash 5-minute candles from 09:15, `t` = bucket start. `v` = cash volume in the bucket.
`oi` = current-month futures OI at the end of the bucket. A full day has 75 candles (last bucket 15:25).
`board_side`/`board_rank` are null if the stock is not in either top 20.

### `GET /api/stream` (Server-Sent Events)
`Content-Type: text/event-stream`. Sends `event: board` with the full `/api/board` JSON
(same query params `replay`, `t` allowed) whenever it changes, checked every 5 s; a
`: keepalive` comment about every 15 s otherwise. Replay data is static, so it is sent once.

```
event: board
data: {"asof":"2026-12-04T15:29:00+05:30", ...}

: keepalive
```
Not compressed. Production is open, so the browser `EventSource` API can connect directly.
If a key is configured, `EventSource` cannot set headers; use a streaming `fetch`
(e.g. `react-native-sse` or `expo/fetch`) so `X-Board-Key` can be sent.

## Errors
| code | body | when |
|---|---|---|
| 401 | `{"error":"unauthorized"}` | `LIVEBOARD_KEY` is set and the header is missing or wrong |
| 404 | `{"detail":"no replay data for 2026-12-10"}` | unknown replay date |
| 404 | `{"detail":"unknown symbol NOPE"}` | unknown symbol |
| 503 | `{"detail":"no data yet"}` | no live and no replay data |

## Not in v1
Order-block zones, alerts, sector filter endpoint. Planned for later stages.
