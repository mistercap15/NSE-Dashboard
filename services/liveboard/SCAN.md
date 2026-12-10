# Droplet scan — SMC and chart patterns

The GitHub Action `.github/workflows/refresh-smc-setups.yml` is unchanged. This is the copy that runs on the droplet from the recorder's 1-minute file. Leave the Action on until a session of `/api/smc?tf=15m` has been checked by hand.

**Why history matters.** Swing length 15 needs a lot of bars before any swing high or low confirms. The recorder only keeps about 80 daily bars and four sessions of 1-minute bars, which is too little: on 10 Dec that left 0 setups on every timeframe because most stocks had no swing high at all (and 1h had fewer than 35 bars). `scan_history.py` therefore pulls about two years of daily, one year of hourly and 60 days of 15-minute candles from Yahoo into `data/scan/hist/<tf>/<SYM>.json` once a day (`liveboard-scan-history.timer`, 08:30 IST). The scan prepends those to the recorder's bars (the recorder wins where both have a day). Patterns still use the recorder-only series.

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

Also enable the history timer, and run it once by hand the first time:

```
sudo cp /opt/liveboard/deploy/liveboard-scan-history.service /etc/systemd/system/
sudo cp /opt/liveboard/deploy/liveboard-scan-history.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now liveboard-scan-history.timer
sudo -u dalal env LIVEFEED_ROOT=/opt/livefeed LIVEBOARD_DATA=/opt/liveboard/data \
  /opt/liveboard/.venv/bin/python scan_history.py
```

## Setup rule

A long needs the last structure break to be bullish, a sweep of lows within 60 bars before that break, and a bullish OB or FVG in discount with reward:risk of at least 1.2 (stop 0.25 ATR beyond the zone). The zone is `ready` when price is in it (or the last bar wicked into it) and `watch` when price is still above it by no more than 4 ATR. Shorts are the mirror and carry `counter_edge`. Each file's `stages` block counts how many symbols got through each step, so a zero result can be traced. `REQUIRE_SWEEP` in `liveboard/scan/setups.py` can be set to `False` to also list structure-only setups (flagged `sweep: false`).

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
