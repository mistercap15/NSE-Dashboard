"""Load previous-trading-day cash OHLC for the zone engine.

Order, per symbol:
  1. /opt/livefeed/prev_ohlc.json written by the recorder's morning refresh
     (Upstox daily candles already pulled for the 50-day ADR).
  2. The same day's bar in adr.json (`to` == previous trading day).
  3. The previous session's 1-minute bars, live/bars_1m_<date>.jsonl
     (first open, high, low, last close).

A file is used only when it is for this session, or its OHLC date is the
previous trading day. A stale file is ignored. The close-distance check that
used to drop high/low is gone: the daily bar is the OHLC.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

# Keep in sync with services/livefeed/prev_ohlc.py.
NSE_HOLIDAYS_2026 = {
    "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03",
    "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26", "2026-09-14",
    "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24", "2026-12-25",
}

_memo: dict = {"key": None, "book": None}


def previous_trading_day(day: dt.date, extra_holidays: set[str] | None = None) -> dt.date:
    hols = set(NSE_HOLIDAYS_2026)
    if extra_holidays:
        hols |= set(extra_holidays)
    d = day - dt.timedelta(days=1)
    while d.weekday() >= 5 or d.isoformat() in hols:
        d -= dt.timedelta(days=1)
    return d


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def ohlc_from_jsonl(path: Path) -> dict[str, dict]:
    """Cash OHLC from a bars_1m jsonl. Bar slots are o, h, l, c, ..."""
    out: dict[str, dict] = {}
    with path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            for sym, b in (row.get("s") or {}).items():
                if not b or len(b) < 4:
                    continue
                o, h, l, c = b[0], b[1], b[2], b[3]
                if o is None and c is None:
                    continue
                cur = out.get(sym)
                if cur is None:
                    out[sym] = {"open": o if o is not None else c, "high": h, "low": l, "close": c if c is not None else o}
                    continue
                if h is not None:
                    cur["high"] = h if cur["high"] is None else max(cur["high"], h)
                if l is not None:
                    cur["low"] = l if cur["low"] is None else min(cur["low"], l)
                if c is not None:
                    cur["close"] = c
    return out


def _norm(row: dict, date: str | None, source: str) -> dict | None:
    high = row.get("high", row.get("h"))
    low = row.get("low", row.get("l"))
    if high is None or low is None:
        return None
    return {
        "open": row.get("open", row.get("o")),
        "high": high,
        "low": low,
        "close": row.get("close", row.get("c")),
        "date": date,
        "source": source,
    }


def _file_applies(payload: dict, session: str, prev: str) -> bool:
    if not payload or not payload.get("symbols"):
        return False
    if payload.get("for_session") == session:
        return True
    return payload.get("date") == prev


def _from_daily_cache(cache_dir: Path, prev: str) -> dict[str, dict]:
    symbols: dict[str, dict] = {}
    if not cache_dir.is_dir():
        return symbols
    for path in cache_dir.glob("*_eq.json"):
        sym = path.name[: -len("_eq.json")]
        rows = _read_json(path)
        if not isinstance(rows, list):
            continue
        bar = next((r for r in rows if isinstance(r, dict) and r.get("date") == prev), None)
        if not bar:
            continue
        norm = _norm(
            {"open": bar.get("open"), "high": bar.get("high"), "low": bar.get("low"), "close": bar.get("close")},
            prev,
            "upstox_daily",
        )
        if norm:
            symbols[sym] = norm
    return symbols


def load_prev_book(root: Path | str, session: str) -> dict:
    """Merged previous-day OHLC for every symbol we can prove is that day."""
    root = Path(root)
    try:
        day = dt.date.fromisoformat(session[:10])
    except ValueError:
        return {"date": None, "for_session": session, "symbols": {}}
    extra = set()
    hol = _read_json(root / "holidays.json")
    if isinstance(hol.get("holidays"), list):
        extra = set(hol["holidays"])
    prev = previous_trading_day(day, extra).isoformat()
    ohlc_path = root / "prev_ohlc.json"
    adr_path = root / "adr.json"
    bars_path = root / "live" / f"bars_1m_{prev}.jsonl"
    cache_dir = root / "cache" / "daily"
    key = (str(root), session, prev, _mtime(ohlc_path), _mtime(adr_path), _mtime(bars_path), _mtime(cache_dir))
    if _memo.get("key") == key and _memo.get("book") is not None:
        return _memo["book"]

    symbols: dict[str, dict] = {}
    payload = _read_json(ohlc_path)
    file_ok = _file_applies(payload, session, prev)
    if file_ok:
        fdate = payload.get("date") or prev
        source = payload.get("source") or "upstox_daily"
        for sym, row in (payload.get("symbols") or {}).items():
            if not isinstance(row, dict):
                continue
            norm = _norm(row, fdate, source)
            if norm:
                symbols[sym] = norm
    else:
        symbols.update(_from_daily_cache(cache_dir, prev))

    adr = _read_json(adr_path)
    for sym, a in (adr.get("adr") or {}).items():
        if sym in symbols or not isinstance(a, dict):
            continue
        if a.get("to") != prev:
            continue
        norm = _norm(
            {"open": a.get("last_open"), "high": a.get("last_high"), "low": a.get("last_low"), "close": a.get("last_close")},
            prev,
            "adr",
        )
        if norm:
            symbols[sym] = norm

    if bars_path.exists():
        for sym, row in ohlc_from_jsonl(bars_path).items():
            if sym in symbols:
                continue
            if row.get("high") is None or row.get("low") is None:
                continue
            row["date"] = prev
            row["source"] = "session_bars"
            symbols[sym] = row

    book = {"date": prev, "for_session": session, "symbols": symbols}
    _memo["key"] = key
    _memo["book"] = book
    return book
