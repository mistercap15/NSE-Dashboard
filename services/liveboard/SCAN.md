# Droplet scan — SMC and chart patterns

The GitHub Action `.github/workflows/refresh-smc-setups.yml` is unchanged. This is the copy that runs on the droplet from the recorder's 1-minute file. Leave the Action on until a session of `/api/smc?tf=15m` has been checked by hand.

The API process does not scan. `scan_intraday.py` is a separate oneshot. It reads `/opt/livefeed/live/bars_1m_<session>.jsonl` and resamples to 15m and 1h. Earlier sessions (up to twelve) are resampled once and cached under `data/scan/history_15m.json` and `history_1h.json`, so a tick only re-reads today. The daily timeframe prepends `/opt/livefeed/cache/daily/<SYM>_eq.json` when that cache exists. Daily candles are not mixed into the 15m or 1h series. A holiday listed in `/opt/livefeed/holidays.json` skips the timer run. It writes:

- `/opt/liveboard/data/scan/smc_15m.json`
- `/opt/liveboard/data/scan/smc_1h.json`
- `/opt/liveboard/data/scan/smc_1d.json`
- `/opt/liveboard/data/scan/patterns_15m.json` (and `_1h`, `_1d`)

`GET /api/smc?tf=` and `GET /api/patterns?tf=` only read those files.

## Install

Copy `services/liveboard` onto `/opt/liveboard` the same way as the board (tar over ssh; leave `data/`, `universe.json`, `adr.json`, and the venv in place). Then:

```
sudo cp /opt/liveboard/deploy/liveboard-scan.service /etc/systemd/system/
sudo cp /opt/liveboard/deploy/liveboard-scan.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now liveboard-scan.timer
```

Restart the API so the new routes load:

```
sudo systemctl restart liveboard
```

The timer fires every 15 minutes from 09:00 to 15:45 IST, Monday to Friday. The script itself skips anything before 09:30, always refreshes 15m, refreshes 1h in the first 20 minutes of each hour, and refreshes 1d from 15:30. `Nice=10` and a 500 MB cap keep it off the API's throat. One worker of uvicorn is unchanged.

## One-off

```
cd /opt/liveboard
LIVEFEED_ROOT=/opt/livefeed LIVEBOARD_DATA=/opt/liveboard/data \
  .venv/bin/python scan_intraday.py --tf 15m
```

A replay of a stored session:

```
.venv/bin/python scan_intraday.py --session 2026-12-08 --tf 15m --t 11:30
```
