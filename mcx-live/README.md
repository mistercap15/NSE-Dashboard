# MCX Gold Mini + Silver Mini T2-B1 automation

Server-side intraday breakout service for **GOLDM** and **SILVERM**. Default mode is **PAPER**. LIVE is wired to Upstox v3 but stays gated until you flip it after the paper week.

The indicator, breakout, stop (`0.35 * daily ATR14`), breakeven (`1.5R`), take-profit (`2.5R`), EOD square-off, and Indian MCX cost/slippage math come from the verified `feed.py`, `strategy.py`, and `runner.py` modules (backtest parity within ₹0.01 after costs).

## What runs on the droplet

| Unit | Role |
|---|---|
| `mcx-api.service` | FastAPI on `127.0.0.1:8091` |
| `mcx-worker.timer` | Weekdays, 8s after every 15m close from 09:15 to 23:45 IST |
| `mcx-eod.timer` | Square-off / recap at 17:25, 23:35, and 00:05 IST |

Caddy terminates HTTPS and reverse-proxies to the API. SQLite WAL lives in `/var/lib/mcx-live/mcx.db`.

## Control plane

All `/api/mcx/*` routes require `Authorization: Bearer $MCX_API_SECRET`. `GET /api/health` is open.

- `GET /api/mcx/status` — mode, armed, live_ready, token, today's GOLDM/SILVERM ideas (visible before any breakout), summary P&L
- `GET /api/mcx/trades?symbol=ALL|GOLDM|SILVERM&mode=PAPER|LIVE`
- `POST /api/mcx/mode` `{ mode, confirm_live? }` — `LIVE` needs `confirm_live: true`, an active trading token, and `MCX_LIVE_ENABLED=true`
- `POST /api/mcx/arm` `{ armed }` — blocks new entries; open positions stay managed
- `POST /api/mcx/kill` `{ confirm: true }` — cancel, flatten, `mode=OFF`, `armed=false`, audit row
- `GET /auth/upstox/login` and `GET /auth/upstox/callback` — daily OAuth for the dedicated trading app. Token is Fernet-encrypted in `kv_state`. Callback redirects to `MCX_MOBILE_RETURN` (default `nserank://mcx/upstox`)

## Guardrails (LIVE)

- `max_lots=1`
- `max_trades_per_symbol_per_day=1`
- `allowed_symbols={GOLDM, SILVERM}`
- stale-candle guard (last completed 15m bar older than 20 minutes)
- ±1.5% price collar vs the trigger
- entry MARKET + immediate exchange `SL-M` + `2.5R` LIMIT; opposite leg cancelled on fill
- `SL-M` modified to breakeven at `1.5R`
- flatten before MCX close

`UpstoxBroker.probe_mcx_orders` is a dry-run (`quantity=0`) that reports whether Upstox currently accepts MCX API orders (`UDAPI1161` means they are disabled). Status exposes that as `upstox_token.mcx_orders_enabled`. `live_ready` is true only when a trading token exists, `MCX_LIVE_ENABLED=true`, and the probe says MCX orders are enabled.

As of late 2026 Upstox documents `UDAPI1161` (MCX orders via API temporarily disabled). PAPER does not need order APIs. Do not flip LIVE until the probe returns enabled.

## Droplet setup

Assumes the existing `nse-order-block` droplet (user `dalal`, Caddy already installed).

```bash
sudo mkdir -p /opt/mcx-live /var/lib/mcx-live /etc/mcx-live
sudo chown dalal:dalal /opt/mcx-live /var/lib/mcx-live
# from a checkout:
./mcx-live/deploy.sh dalal@DROPLET
```

Create `/etc/mcx-live/env` from `.env.example` (mode 600). Generate secrets:

```bash
openssl rand -hex 32   # MCX_API_SECRET
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Register a **dedicated** Upstox Trading API app (orders). Set its redirect URI to `https://<mcx-host>/auth/upstox/callback`. Keep `UPSTOX_ANALYTICS_TOKEN` for candles.

Merge `systemd/Caddyfile.snippet` into `/etc/caddy/Caddyfile` (pick a hostname) and `sudo systemctl reload caddy`.

On Vercel set:

```
MCX_DROPLET_URL=https://<mcx-host>
MCX_API_SECRET=<same secret as the droplet>
```

The dashboard proxy is `GET|POST /api/mcx/...` (PIN session required). If `MCX_DROPLET_URL` is unset it returns HTTP 503 `{ configured: false, error: "MCX Droplet URL not configured" }`.

## Daily operation

1. Leave mode at `PAPER` for the first week.
2. Each morning open `/auth/upstox/login` (status.login_url) if you want LIVE later that day. PAPER only needs the analytics token.
3. Ideas for GOLDM and SILVERM appear on `/api/mcx/status` after the first worker tick, including before a breakout.
4. Arm/disarm with `POST /api/mcx/arm`. Kill with `POST /api/mcx/kill`.

Flip to LIVE only when:

- paper trades match the research ledger
- the dry-run probe reports `mcx_orders_enabled: true`
- `MCX_LIVE_ENABLED=true` is set and the API is restarted
- `POST /api/mcx/mode` is sent with `{ "mode": "LIVE", "confirm_live": true }`

## Tests

```bash
cd mcx-live
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest -q
```

## Seed history

See `seed/README.md`. Without the original expired-contract CSVs the service bootstraps from the live MCX master plus ~120 days of Upstox 15m candles.
