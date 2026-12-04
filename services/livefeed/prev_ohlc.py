"""Previous trading day's cash OHLC, written from the daily candles the
recorder already downloads for ADR. No network and no token.

File: <LIVEFEED_ROOT>/prev_ohlc.json
  {date, for_session, source, n, symbols: {SYM: {o, h, l, c}}}

`date` is the trading day of the OHLC. `for_session` is the session that
uses it as "previous day" (the next session after `date`).
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

# Keep in sync with liveboard.zones.prevday.NSE_HOLIDAYS_2026.
NSE_HOLIDAYS_2026 = {
    "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03",
    "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26", "2026-09-14",
    "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24", "2026-12-25",
}


def previous_trading_day(day: dt.date, extra_holidays: set[str] | None = None) -> dt.date:
    hols = set(NSE_HOLIDAYS_2026)
    if extra_holidays:
        hols |= set(extra_holidays)
    d = day - dt.timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in hols:
        d -= dt.timedelta(days=1)
    return d


def payload_from_adr(adr: dict, day: str) -> dict:
    """Symbols whose adr.json daily bar is exactly `day`."""
    symbols = {}
    for sym, a in (adr.get("adr") or {}).items():
        if a.get("to") != day:
            continue
        if a.get("last_high") is None or a.get("last_low") is None:
            continue
        symbols[sym] = {
            "o": a.get("last_open"),
            "h": a["last_high"],
            "l": a["last_low"],
            "c": a.get("last_close"),
        }
    return {"date": day, "source": "upstox_daily", "n": len(symbols), "symbols": symbols}


def payload_from_cache(cache_dir: Path, day: str) -> dict:
    """One row per symbol from cache/daily/<SYM>_eq.json for `day`."""
    symbols = {}
    cache_dir = Path(cache_dir)
    if not cache_dir.is_dir():
        return {"date": day, "source": "upstox_daily", "n": 0, "symbols": symbols}
    for path in sorted(cache_dir.glob("*_eq.json")):
        sym = path.name[: -len("_eq.json")]
        try:
            rows = json.loads(path.read_text())
        except Exception:
            continue
        bar = next((r for r in rows if r.get("date") == day), None)
        if not bar or bar.get("high") is None or bar.get("low") is None:
            continue
        symbols[sym] = {
            "o": bar.get("open"),
            "h": bar["high"],
            "l": bar["low"],
            "c": bar.get("close"),
        }
    return {"date": day, "source": "upstox_daily", "n": len(symbols), "symbols": symbols}


def symbols_for_day(bars_by_symbol: dict, day: str) -> dict:
    """Keep the daily bar dated exactly `day`. A later or earlier bar is not that session."""
    symbols = {}
    for sym, rows in bars_by_symbol.items():
        bar = None
        for row in rows or []:
            if row.get("date") == day:
                bar = row
        if not bar or bar.get("high") is None or bar.get("low") is None:
            continue
        symbols[sym] = {
            "o": bar.get("open", bar.get("o")),
            "h": bar.get("high", bar.get("h")),
            "l": bar.get("low", bar.get("l")),
            "c": bar.get("close", bar.get("c")),
        }
    return symbols


def baseline_is_current(adr_asof: str | None, prev: str, prev_ohlc: dict | None, min_n: int = 50) -> bool:
    """Skip the morning download only when adr.json and prev_ohlc.json are both for `prev`."""
    if adr_asof != prev or not prev_ohlc:
        return False
    n = prev_ohlc.get("n")
    if n is None:
        n = len(prev_ohlc.get("symbols") or {})
    return prev_ohlc.get("date") == prev and int(n) >= min_n


def build_payload(root: Path, session_day: dt.date, extra_holidays: set[str] | None = None) -> dict:
    """Previous-day OHLC for `session_day` from the daily cache, then adr.json."""
    root = Path(root)
    prev = previous_trading_day(session_day, extra_holidays).isoformat()
    payload = payload_from_cache(root / "cache" / "daily", prev)
    if payload["n"] == 0:
        try:
            adr = json.loads((root / "adr.json").read_text()) if (root / "adr.json").exists() else {}
        except Exception:
            adr = {}
        payload = payload_from_adr(adr, prev)
    payload["for_session"] = session_day.isoformat()
    payload["date"] = prev
    return payload


def write_prev_ohlc(path: Path, payload: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = dict(payload)
    body.setdefault("generated", dt.datetime.now(IST).isoformat(timespec="seconds"))
    body["n"] = len(body.get("symbols") or {})
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(body, separators=(",", ":")))
    tmp.replace(path)
