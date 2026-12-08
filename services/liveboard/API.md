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
  "updated_at": "15:29",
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

`updated_at` is the `HH:MM` IST label of the latest 1-minute bar in the response (the replay clock, or the live state's minute).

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

### `GET /api/zones/{sym}?tf=5m`

Order blocks, fair value gaps, liquidity and market structure for one symbol, plus the 5-minute candles to draw them. `tf` must be `5m` (anything else → `400`). `replay` and `t` work the same way as `/api/board`.

Detection uses **cash** 5-minute candles resampled from the 1-minute bars. The recorder stores futures as a close (and OI), not a high/low, so each 5-minute candle carries `fc` and structure events set `futures_aligned` when that futures close moved with the break. Zones are not computed on the futures series.

**Order block.** The zone is the **candle body** (`max(open, close)` to `min(open, close)`). A doji with no body uses the full high-low range and is marked `basis: "range"`. A bullish block is the last down candle before an up move that **closes above a prior swing high**; the rally from that candle's low to the break close must be at least `1.5×` the average 5-minute range. Bearish is the mirror (last up candle before a close through a swing low). Bodies thinner than `0.15×` the average range are dropped. **Mitigated** when a later candle trades through the 50% level (bullish: low ≤ mid). **Invalidated** when a later candle closes beyond the far side.

**Fair value gap.** Bullish: `low[i] > high[i-2]`. The gap is filled when a later low reaches the far side. Bearish is the mirror. Gaps thinner than `0.25×` the average range are ignored.

**Liquidity.** Swing highs (buy-side) and swing lows (sell-side), equal highs/lows within `0.15%`, previous-day high/low, and the opening-range high/low (09:15–09:30). A level is **swept** when a later candle wicks through it and closes back. A close beyond the level is a break, not a sweep. Previous-day OHLC is the previous trading day's cash bar: `prev_ohlc.json` from the recorder's morning refresh (the same Upstox daily candles used for the 50-day ADR), then that day's row in `adr.json`, then the previous session's `live/bars_1m_<date>.jsonl`. `prev_ohlc.source` is `upstox_daily`, `adr`, or `session_bars`. A stale file from another session is ignored.

**Structure.** Swings need 3 bars on each side before they count, so the newest candles do not repaint older swings. The first break of the session is a **BOS**. A later break in the same direction is a BOS. The first break the other way is a **CHoCH**.

**Entry flag** (`pullback into zone`), only for a name that is on the bullish or bearish top 20. Bullish requires a sell-side sweep, then a bullish BOS or CHoCH, then price back inside an unmitigated bullish order block or unfilled bullish gap whose midpoint is in the **discount** of that move (below the midpoint of the swept low and the high made after the sweep). Suggested entry is the zone top, stop is beyond the zone bottom by `0.15×` the average 5-minute range, target is the nearest unswept buy-side liquidity. The flag is set only when reward:risk is at least **1.2**. Bearish is the mirror (entry at the zone bottom, premium of the setup).

A symbol's detectors rerun only when its 1-minute bars change. Distance and the entry flag are applied from the cached zones plus the latest LTP.

```json
{
  "symbol": "POLYCAB",
  "session": "2026-12-04",
  "mode": "replay",
  "tf": "5m",
  "replay_time": "15:05",
  "updated_at": "15:05",
  "asof": "2026-12-04T15:05:00+05:30",
  "ob_basis": "body",
  "board_side": "bearish",
  "board_rank": 12,
  "ltp": 7335.5,
  "prev_ohlc": {"date": "2026-12-03", "open": 7480.0, "high": 7550.0, "low": 7460.0, "close": 7513.0, "source": "upstox_daily"},
  "dealing_range": {"high": 7354.5, "high_t": "13:40", "low": 7305.5, "low_t": "14:50", "equilibrium": 7330.0},
  "candles_5m": [{"t": "15:05", "o": 7334.5, "h": 7335.5, "l": 7334.0, "c": 7335.5, "v": 2716, "fc": 7360.0}],
  "order_blocks": [{
    "id": "ob2", "kind": "order_block", "side": "bearish", "basis": "body",
    "t": "14:35", "break_t": "14:45", "top": 7339.5, "bottom": 7333.5, "mid": 7336.5,
    "status": "active", "mitigated": false, "mitigated_at": null,
    "invalidated": false, "invalidated_at": null, "futures_aligned": true
  }],
  "fvgs": [{
    "id": "fvg1", "kind": "fvg", "side": "bearish", "t": "11:35",
    "top": 7431.0, "bottom": 7411.0, "mid": 7421.0,
    "status": "active", "filled": false, "filled_at": null
  }],
  "liquidity": [{
    "id": "lq8", "kind": "swing_low", "side": "sell", "price": 7386.0,
    "t": "10:30", "count": 1, "swept": false, "swept_at": null
  }],
  "structure": [{
    "id": "ms6", "kind": "BOS", "side": "bearish", "t": "14:45",
    "price": 7311.0, "level": 7332.0, "level_t": "13:30", "futures_aligned": true
  }],
  "nearest_zone": {"kind": "order_block", "zone_id": "ob2", "side": "bearish", "t": "14:35", "top": 7339.5, "bottom": 7333.5, "distance_pct": 0.0},
  "entry_flag": true,
  "entry": {
    "flag": "pullback into zone", "side": "bearish", "zone_kind": "order_block", "zone_id": "ob2",
    "entry": 7333.5, "stop": 7341.91, "target": 7305.5, "target_kind": "swing_low", "target_t": "14:50",
    "rr": 3.33, "sweep_kind": "swing_high", "sweep_t": "13:40", "structure_kind": "BOS", "structure_t": "14:45"
  }
}
```

`dealing_range` is the latest confirmed swing high and swing low (context for the chart). The entry's discount/premium uses the setup range described above, which can differ. `status` on a block is `active`, `mitigated` or `invalidated`. On a gap it is `active` or `filled`. `distance_pct` is 0 when the last price is inside the zone.

### `GET /api/zones/board?tf=5m`

Compact rows for the current top 20 bullish and top 20 bearish names. Same `replay` and `t` parameters.

```json
{
  "session": "2026-12-04",
  "mode": "replay",
  "tf": "5m",
  "replay_time": "15:05",
  "updated_at": "15:05",
  "asof": "2026-12-04T15:05:00+05:30",
  "counts": {"bullish": 20, "bearish": 20, "entry_flags": 1},
  "symbols": [{
    "symbol": "POLYCAB", "side": "bearish", "rank": 12, "ltp": 7335.5, "strength": -0.42,
    "bar_time": "15:05",
    "nearest_zone": {"kind": "order_block", "zone_id": "ob2", "side": "bearish", "t": "14:35", "first_seen": "14:40", "top": 7339.5, "bottom": 7333.5, "distance_pct": 0.0},
    "buy_zone": null,
    "sell_zone": {"kind": "order_block", "t": "14:35", "first_seen": "14:40", "top": 7339.5, "bottom": 7333.5, "mid": 7336.5, "members": [{"kind": "order_block", "t": "14:35", "top": 7339.5, "bottom": 7333.5}]},
    "entry_flag": true,
    "entry": {"flag": "pullback into zone", "side": "bearish", "zone_kind": "order_block", "zone_id": "ob2", "entry": 7333.5, "stop": 7341.91, "target": 7305.5, "target_kind": "swing_low", "rr": 3.33}
  }]
}
```
`entry` is the same object as on `/api/zones/{sym}`. `nearest_zone.distance_pct` is the gap from the last price to the closest active block or gap, or 0 when price is inside it.

The zone `entry_flag` is only true on a bar where price is inside the zone. It is not a trade list. Use `/api/signals` for signals that stay on the book after that bar.

`buy_zone` and `sell_zone` are on each `/api/zones/board` row as well as on `/api/zones/{sym}`. `buy_zone` is the base of the day's up-move, not the gap nearest the last price. Active bullish order blocks and fair value gaps whose own top is at or below the 50% level of the session's low-to-high range so far are merged when they overlap or the gap between them is at most 10% of the stock's ADR. The lowest of those bands is `buy_zone`. `sell_zone` is the mirror above the 50% level, the highest band. `kind` is `order_block`, `fvg`, or `merged`. `members` lists the pieces. Either value is null when no band qualifies. Both are computed only from candles up to the requested bar. `nearest_zone` is unchanged.

`updated_at` on `/api/zones/{sym}` and `/api/zones/board` is the `HH:MM` of the latest bar. `first_seen` on an order block, a gap, `nearest_zone`, `buy_zone` and `sell_zone` is the close of the 5-minute candle that formed it (`t` plus 5 minutes). A bar labeled 09:35 is knowable at 09:40.

### `GET /api/signals`

The day's trade signals. `replay` and `t` match the other routes. A replay of **today** uses the recorder's `bars_1m_<date>.jsonl` when there is no `replay.json` yet, and `t` cuts that session at the requested minute. With no `replay` parameter the feed is the live session.

The book is walked once per new 1-minute bar. The cache key is `(mode, session, latest bar minute)`. `/api/signals` and `/api/actions` share that walk, so a poll every few seconds does not recompute the session. The first request of a new minute still walks the symbols once.

A signal is the same plan as `/api/actions`. It is written when a top-10 name's action **first** becomes `WATCH` or `ENTER`: the pullback zone (or the deep zone, when that is the zone price can actually reach) has reward:risk of at least 1.2. **Grade A** had a liquidity sweep before the latest BOS/CHoCH. **Grade B** did not. The stop is 5% of that symbol's ADR beyond the far side of the zone. The target is the nearest unswept opposing level (previous day, swing, equal highs/lows, opening range, or the day's high/low). No new idea before 09:45 or at/after 14:30. One finished winner or loser per symbol per day; an idea that expired or was missed can be replaced if price sets up again.

`zone` is the band the limit is planned from. `deep_zone` is the base of the day's range when that is a different, better price; otherwise null. `time` is the 5-minute candle open that armed the signal. `shown_at` is when it was knowable: that candle's close, five minutes later. Nothing before `shown_at` can be a fill.

The 60-minute clock starts at that first approach (`shown_at`), not when a far zone was first spotted. The idea stays `waiting_fill` while the close is still within 0.3 ADR of its zone, even if the hour has passed. The accepted plan is not re-priced every bar. It expires, with `reason`, when the zone breaks, price closes through the stop, price leaves the zone after the hour (`Left the zone`), or the clock reaches 15:15 (`Session closed`). A `filled` trade still open at 15:15 expires the same way.

| `status` | meaning |
|---|---|
| `waiting_fill` | Knowable, and the limit has not been touched on a later bar. |
| `filled` | A bar after `shown_at` traded the entry and did not also trade the target or the stop. The trade is open. |
| `win` | Filled, then a later bar traded the target (the stop is checked first if both print). |
| `loss` | Filled, then a later bar traded the stop. |
| `missed` | The entry and the target or the stop printed in the same candle, including the candle that armed the signal. Not a fill. |
| `expired` | See `reason`: `Zone broken`, `Price is through the stop`, `Left the zone`, or `Session closed`. |

`summary.wins` and `summary.losses` count only `win` and `loss`. `summary.filled` is wins + losses + trades still `filled`. `summary.open` is `waiting_fill` plus `filled`. `summary.missed` and `summary.expired` are separate. The book is stored at `data/signals/<session>.json` (not in git).

```json
{
  "session": "2026-12-04",
  "mode": "replay",
  "replay_time": "15:15",
  "through": "15:15",
  "updated_at": "15:15",
  "summary": {"count": 4, "wins": 1, "losses": 1, "open": 0, "filled": 2, "missed": 0, "expired": 2},
  "signals": [{
    "id": "2026-12-04:POLYCAB:14:35:bearish",
    "symbol": "POLYCAB", "side": "bearish", "grade": "A", "rank": 4,
    "time": "14:35", "shown_at": "14:40",
    "zone": {"kind": "order_block", "t": "14:20", "top": 7340.0, "bottom": 7333.0},
    "entry": 7333.0, "stop": 7351.0, "target": 7305.5, "target_kind": "day_low", "rr": 1.53,
    "structure_kind": "BOS", "structure_t": "14:25", "sweep_kind": "swing_high", "sweep_t": "13:40",
    "status": "win", "status_time": "15:00", "fill_time": "14:45", "reason": null,
    "deep_zone": {"top": 7380.0, "bottom": 7360.0}
  }]
}
```

`side` on a signal stays `bullish` or `bearish`. `fill_time` is null until status is `filled`, `win` or `loss`. `reason` is null unless the status is `expired` or `missed`. An `ENTER` row on `/api/actions` is the same plan as an idea that is `waiting_fill` or `filled` for that symbol.

### `GET /api/actions`

One row for each of the top 10 bullish names (`side: "long"`) and the top 10 bearish names (`side: "short"`). Same `replay` and `t` as the other routes. Computed in the same once-per-minute walk as `/api/signals`.

`updated_at` on the payload and on each row is the latest bar's `HH:MM`.

| field | meaning |
|---|---|
| `symbol` | NSE symbol |
| `side` | `long` or `short` |
| `state` | `WAIT`, `WATCH`, `ENTER`, `IN_TRADE`, or `AVOID` |
| `reason` | one plain-English line |
| `ltp` | last price |
| `pullback_zone` | `{top, bottom}` of the nearest active zone in the trade direction, or null |
| `deep_zone` | `{top, bottom}` of `buy_zone` (long) or `sell_zone` (short), or null |
| `plan` | `{entry, stop, target, rr, valid_until}` for the plan below, or null |
| `distance_to_entry_pct` | \|ltp − entry\| / ltp × 100, or null |
| `distance_adr` | \|ltp − entry\| / ADR, or null |
| `grade` | `A` if a sweep preceded the latest BOS/CHoCH, `B` if the break had no sweep, otherwise null |
| `updated_at` | `HH:MM` |

The plan uses the pullback zone when price is within 0.3 ADR of it and that zone's reward:risk is at least 1.2. Otherwise it uses the deep zone when that plan's reward:risk is at least 1.2. The deep zone is still reported on the row either way. Entry is the near edge (long: zone top, short: zone bottom). Stop is 5% of ADR beyond the far edge. Target is the nearest unswept opposing level. `valid_until` is `14:30` for a new entry and `15:15` while a trade is open.

| state | when |
|---|---|
| `WAIT` | Before 09:45, reason exactly `Zones still forming`. Also when price is more than 0.3 ADR from both zones. |
| `WATCH` | Within 0.3 ADR of a zone whose plan has reward:risk ≥ 1.2, and price is not yet at the entry. Reason tells you to place the limit. |
| `ENTER` | Price is within 0.05 ADR of the entry and not through the stop. The same symbol has an idea on `/api/signals` in `waiting_fill` or `filled`, with this entry, stop and target. |
| `IN_TRADE` | This symbol's signal is `filled` and still open. `reason` includes the live P&L in R, for example `In trade: +0.4R`. |
| `AVOID` | The zone is broken, reward:risk is under 1.2, price is through the stop, or it is 14:30 or later and the name is not in a trade (`No new entries after 14:30`). |

```json
{
  "session": "2026-12-08",
  "mode": "replay",
  "replay_time": "11:30",
  "updated_at": "11:30",
  "symbols": [{
    "symbol": "TATAELXSI",
    "side": "long",
    "state": "WATCH",
    "reason": "Place a limit at 3972, stop 3955, target 4030 (1.9R)",
    "ltp": 4010.0,
    "pullback_zone": {"top": 3980.1, "bottom": 3964.0},
    "deep_zone": {"top": 3980.1, "bottom": 3964.0},
    "plan": {"entry": 3972.0, "stop": 3955.0, "target": 4030.0, "rr": 1.9, "valid_until": "14:30"},
    "distance_to_entry_pct": 0.95,
    "distance_adr": 0.34,
    "grade": "B",
    "updated_at": "11:30"
  }]
}
```

The numbers in that example are the shape of the payload, not a live print.

## Errors
| code | body | when |
|---|---|---|
| 400 | `{"detail":"only tf=5m is supported"}` | `tf` is not `5m` |
| 401 | `{"error":"unauthorized"}` | `LIVEBOARD_KEY` is set and the header is missing or wrong |
| 404 | `{"detail":"no replay data for 2026-12-10"}` | no replay file and no `bars_1m` for that date |
| 404 | `{"detail":"unknown symbol NOPE"}` | unknown symbol |
| 503 | `{"detail":"no data yet"}` | no live and no replay data |

## Not in v1
Push alerts and a sector filter endpoint. Planned for later. Nothing in this API places an order.

