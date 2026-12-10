"""Longer bar history for the scanner, kept in data/scan/hist/<tf>/<SYM>.json.

Swing length 15 needs far more than the recorder keeps: the daily cache holds
about 80 bars and the 1-minute files only a few sessions. With that little
history no swing high or low confirms on many stocks, so there is no structure
to trade. This module pulls daily, hourly and 15-minute candles from Yahoo
once a day (scan_history.py) and the scan prepends them to what the recorder
has. A row is {"t", "o", "h", "l", "c"}. Daily "t" is YYYY-MM-DD; intraday is
"YYYY-MM-DD HH:MM" in IST, bucketed from 09:15 like the recorder's own bars.
"""
from __future__ import annotations

import datetime as dt
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# tf -> (yahoo range, yahoo interval, rows to keep)
SOURCES = {
    "1d": ("2y", "1d", 520),
    "1h": ("1y", "60m", 800),
    "15m": ("60d", "15m", 1000),
}
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}.NS?range={rng}&interval={itv}"
LAST_MINUTE = "15:29"  # drop the 15:30 closing-auction print


def hist_dir(data_root: Path, tf: str) -> Path:
    return data_root / "scan" / "hist" / tf


def parse_chart(body: dict, tf: str) -> list[dict]:
    """Yahoo chart JSON to rows. Returns [] when the payload has no candles."""
    try:
        result = body["chart"]["result"][0]
        stamps = result["timestamp"]
        q = result["indicators"]["quote"][0]
    except (KeyError, IndexError, TypeError):
        return []
    rows = []
    for i, ts in enumerate(stamps or []):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c):
            continue
        when = dt.datetime.fromtimestamp(ts + 19800, dt.timezone.utc).replace(tzinfo=None)
        if tf == "1d":
            label = when.strftime("%Y-%m-%d")
        else:
            label = when.strftime("%Y-%m-%d %H:%M")
            if label[11:] > LAST_MINUTE or label[11:] < "09:15":
                continue
        rows.append({"t": label, "o": float(o), "h": float(h), "l": float(l), "c": float(c)})
    rows.sort(key=lambda r: r["t"])
    return rows


def fetch_symbol(sym: str, tf: str, timeout: float = 20.0, tries: int = 3) -> list[dict]:
    rng, itv, keep = SOURCES[tf]
    url = URL.format(sym=urllib.parse.quote(sym), rng=rng, itv=itv)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return parse_chart(json.load(resp), tf)[-keep:]
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return []
            time.sleep(2 * (attempt + 1))
        except Exception:
            time.sleep(1 + attempt)
    return []


def refresh(data_root: Path, symbols: list[str], tf: str, pause: float = 0.1, fetch=fetch_symbol) -> dict:
    out = hist_dir(data_root, tf)
    out.mkdir(parents=True, exist_ok=True)
    ok = 0
    failed: list[str] = []
    for sym in symbols:
        rows = fetch(sym, tf)
        if len(rows) < 20:
            failed.append(sym)
            continue
        path = out / f"{sym}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rows))
        tmp.replace(path)
        ok += 1
        if pause:
            time.sleep(pause)
    meta = {"tf": tf, "fetched": dt.datetime.now(dt.timezone.utc).astimezone().isoformat(timespec="seconds"),
            "symbols": ok, "failed": failed}
    (out / "_meta.json").write_text(json.dumps(meta))
    return meta


def load(data_root: Path, tf: str, symbol: str) -> list[dict]:
    path = hist_dir(data_root, tf) / f"{symbol}.json"
    try:
        rows = json.loads(path.read_text())
    except Exception:
        return []
    return [r for r in rows if isinstance(r, dict) and "t" in r] if isinstance(rows, list) else []


def meta(data_root: Path, tf: str) -> dict | None:
    try:
        return json.loads((hist_dir(data_root, tf) / "_meta.json").read_text())
    except Exception:
        return None


def merge_daily(long_rows: list[dict], recorder_rows: list[dict], before: str | None, keep: int = 500) -> list[dict]:
    """Yahoo daily rows plus the recorder cache. The recorder wins on a shared date."""
    by_day = {r["t"]: r for r in long_rows if not before or r["t"] < before}
    for r in recorder_rows:
        by_day[r["t"]] = r
    return [by_day[d] for d in sorted(by_day)][-keep:]


def merge_intraday(long_rows: list[dict], recorder_rows: list[dict], before: str | None, keep: int = 900) -> list[dict]:
    """Yahoo rows for the days the recorder has no bars, then the recorder's own."""
    if recorder_rows:
        first = min(r["t"][:10] for r in recorder_rows)
    else:
        first = before
    head = [r for r in long_rows if (not first or r["t"][:10] < first) and (not before or r["t"][:10] < before)]
    return (head + list(recorder_rows))[-keep:]
