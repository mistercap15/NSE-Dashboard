# Droplet services

Two Python services run on the droplet **nse-order-block** (`168.144.220.111`). They are separate from the Next.js dashboard, which stays on Vercel. This folder is the source for those services. Secrets stay on the droplet (`/etc/livefeed/env` and `/etc/liveboard/env`, mode 600). The committed env files are examples with placeholder names only.

## What runs there

**livefeed** records the Upstox V3 market-data websocket (read-only). Code is in `/opt/livefeed`, run as user `dalal`.

- `livefeed.timer` starts `livefeed.service` Monday–Friday at **09:00 IST**.
- The recorder stops itself at **15:40 IST**.
- `livefeed-stop.timer` is a backstop that stops the service at **15:45 IST**.
- Weekends and NSE holidays exit without recording. Session files go under `/opt/livefeed/sessions/`. While the market is open it also writes `/opt/livefeed/live/state.json` (about every 3 seconds) and `/opt/livefeed/live/bars_1m_<session>.jsonl`.

**liveboard** is the Live Board API (FastAPI). It stays up (`Restart=always`) and listens on `127.0.0.1:8088`. Caddy terminates TLS and reverse-proxies **https://168-144-220-111.sslip.io**. The HTTP contract is in `liveboard/API.md`.

The key is optional. Production runs open: `LIVEBOARD_KEY` is unset, so clients do not send `X-Board-Key`. Set `LIVEBOARD_KEY` in `/etc/liveboard/env` only when that header should be required (`Authorization: Bearer` is accepted as well). `/api/health` stays open either way.

`GET /api/zones/{sym}` and `GET /api/zones/board` add 5-minute order blocks, fair value gaps, liquidity and BOS/CHoCH for the top 20 names on each side. Previous-day high/low come from `/opt/livefeed/prev_ohlc.json`, written by the morning refresh from the daily candles it downloads (also stored under `/opt/livefeed/cache/daily/`). The contract is in `liveboard/API.md`.

## Deploy

From a checkout of this repo, sync the code directories. Leave `/etc/livefeed/env` and `/etc/liveboard/env` on the droplet. The excludes skip the local venv, recorder sessions, and the live jsonl files so a deploy does not wipe them (`--delete` is omitted for the same reason: the droplet keeps `holidays.json` and other local files).

```bash
rsync -a \
  --exclude '.venv' --exclude '__pycache__' --exclude '*.pyc' \
  --exclude 'sessions' --exclude 'live' \
  --exclude '*.jsonl' --exclude '*.jsonl.gz' \
  --exclude '.env' \
  services/livefeed/ dalal@168.144.220.111:/opt/livefeed/

rsync -a \
  --exclude '.venv' --exclude '__pycache__' --exclude '*.pyc' \
  --exclude '.env' \
  services/liveboard/ dalal@168.144.220.111:/opt/liveboard/
```

On the droplet, install the units and restart. Create the Python venvs once (`python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`) if they are not already there.

```bash
sudo cp /opt/livefeed/systemd/livefeed.service \
        /opt/livefeed/systemd/livefeed.timer \
        /opt/livefeed/systemd/livefeed-stop.service \
        /opt/livefeed/systemd/livefeed-stop.timer \
        /etc/systemd/system/
sudo cp /opt/liveboard/deploy/liveboard.service /etc/systemd/system/
sudo cp /opt/liveboard/deploy/Caddyfile /etc/caddy/Caddyfile
sudo systemctl daemon-reload
sudo systemctl enable --now livefeed.timer livefeed-stop.timer liveboard.service
sudo systemctl restart liveboard
sudo systemctl reload caddy
```

`livefeed.timer` starts the recorder on the next weekday morning. To restart a session that is already running: `sudo systemctl restart livefeed`.

## Replay data

`data/replay/` is not in git. The Friday 4 Dec 2026 snapshot (`replay.json`) is about 3.8 MB, over the size we keep in this repo. The API reads it from `data/replay/<date>/replay.json` (`LIVEBOARD_DATA`, default `/opt/liveboard/data`).

Rebuild with the scripts in `services/liveboard/`. They expect `universe.json` and `adr.json` next to the scripts (those files live in `services/livefeed/`) and write under `replay/<date>/`, not `data/replay/`. `build_replay.py` also needs `replay/<date>/prev_close_cash.json` (symbol to previous cash close). `fetch_replay_candles.py` does not write that file; supply it before building.

```bash
cd services/liveboard
ln -sfn ../livefeed/universe.json universe.json
ln -sfn ../livefeed/adr.json adr.json
# UPSTOX_ANALYTICS_TOKEN must already be set in the environment.
python fetch_replay_candles.py 2026-12-04 2026-12-03
# then add replay/2026-12-04/prev_close_cash.json
python build_replay.py 2026-12-04
mkdir -p data/replay/2026-12-04
cp replay/2026-12-04/replay.json data/replay/2026-12-04/replay.json
```

Copy `data/replay/<date>/replay.json` to `/opt/liveboard/data/replay/<date>/` on the droplet and `sudo systemctl restart liveboard`.
