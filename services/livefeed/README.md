# Live feed on droplet nse-order-block (dalal-live-board server)

Code: /opt/livefeed (owner dalal), venv /opt/livefeed/.venv
Token: /etc/livefeed/env (mode 600, owner dalal), loaded by systemd EnvironmentFile. Never print it.
Sessions: /opt/livefeed/sessions/YYYY-MM-DD/{ticks,board,status.json,recorder.log,summary.txt}
Old sessions are deleted after 30 days at the start of each run.

Schedule (Asia/Kolkata):
- livefeed.timer starts livefeed.service Mon-Fri 09:00, before 09:15. That refresh rewrites
  `universe.json` (F&O lot file + Upstox instrument master) and `adr.json` (50-day daily candles
  through the previous trading day). The same download writes `/opt/livefeed/cache/daily/<SYM>_eq.json`
  and `/opt/livefeed/prev_ohlc.json` straight from those candles. It then connects and stops itself at 15:40.
  A repo copy of `adr.json` / `universe.json` is replaced on that run; nothing has to be restored first.
  `fetch-prev-ohlc` does the candle download immediately (token from the environment, never printed)
  when you cannot wait for the timer. `write-prev-ohlc` only reads `cache/daily` and does not call Upstox.
- livefeed-stop.timer is a backstop that stops the service at 15:45.
- Weekends and NSE 2026 holidays (list in recorder.py, extra dates in /opt/livefeed/holidays.json
  {"holidays": ["YYYY-MM-DD"]}) exit quietly. If by 09:40-15:00 the feed has only sent the initial
  snapshot and no live updates for 2 minutes, it also exits quietly as a closed day.

Reliability changes vs the 4 Dec box test:
- Board snapshots come from a 1-second wall-clock loop, independent of message flow (09:20-15:30).
- Stop time is enforced by that clock loop (racing the websocket recv), a hard-exit thread 45 s later,
  systemd WatchdogSec=180, and the 15:45 stop timer.
- Keepalive ping 30 s / timeout 60 s (was 20/20). During market hours, 45 s with no data forces a reconnect.
- Reconnect backoff 1, 2, 5, 10, 20, 30 s (was doubling to 60 s); resets after a connection that lived 60 s.

Useful:
  systemctl list-timers | grep livefeed
  journalctl -u livefeed -f
  sudo -u dalal /opt/livefeed/.venv/bin/python /opt/livefeed/recorder.py selftest   (needs env; use systemd-run)
  sudo -u dalal /opt/livefeed/.venv/bin/python /opt/livefeed/summarize.py YYYY-MM-DD
