"""Resample livefeed 1-minute bars and prepend cached history.

A 1-minute bar from the recorder is [open, high, low, close, vtt, fut, oi].
15-minute buckets start at 09:15. Hour buckets are 09:15-10:15, 10:15-11:15,
and so on through 14:15-15:15. Daily history, when the morning cache has it,
is prepended so a swing of length 15 has bars to stand on.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..engine import SESSION_MINUTES


def _row(t: str, o, h, l, c) -> dict:
    return {"t": t, "o": float(o), "h": float(h), "l": float(l), "c": float(c)}


def session_minutes(minutes: list[str], through: str | None) -> list[str]:
    out = [m for m in minutes if m in SESSION_MINUTES or (len(m) == 5 and "09:15" <= m <= "15:29")]
    if through:
        out = [m for m in out if m <= through[:5]]
    return out


def resample(minutes: list[str], bars: dict[str, list], bucket: int) -> list[dict]:
    """bucket is 15 or 60. 60 means the six session hours starting at 09:15."""
    rows = []
    cur = None
    origin = 9 * 60 + 15
    for m in minutes:
        b = bars.get(m)
        if not b or len(b) < 4 or b[3] is None:
            continue
        hh, mm = int(m[:2]), int(m[3:5])
        total = hh * 60 + mm
        if bucket == 60:
            step = ((total - origin) // 60) * 60
            start = origin + max(0, step)
        else:
            step = ((total - origin) // bucket) * bucket
            start = origin + max(0, step)
        label = f"{start // 60:02d}:{start % 60:02d}"
        o, h, l, c = b[0], b[1], b[2], b[3]
        if cur is None or cur["t"] != label:
            cur = _row(label, o if o is not None else c, h if h is not None else c, l if l is not None else c, c)
            rows.append(cur)
        else:
            if h is not None:
                cur["h"] = max(cur["h"], h)
            if l is not None:
                cur["l"] = min(cur["l"], l)
            cur["c"] = c
    return rows


def daily_history(cache_dir: Path, symbol: str, before: str | None) -> list[dict]:
    path = cache_dir / f"{symbol}_eq.json"
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text())
    except Exception:
        return []
    rows = raw if isinstance(raw, list) else raw.get("candles") or raw.get("bars") or []
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        o = r.get("open", r.get("o"))
        h = r.get("high", r.get("h"))
        l = r.get("low", r.get("l"))
        c = r.get("close", r.get("c"))
        day = str(r.get("date") or r.get("t") or "")[:10]
        if None in (o, h, l, c) or not day:
            continue
        if before and day >= before:
            continue
        out.append(_row(day, o, h, l, c))
    out.sort(key=lambda r: r["t"])
    return out[-80:]


def load_symbol_minutes(bars_path: Path, through: str | None = None) -> tuple[list[str], dict[str, dict]]:
    """Read one bars_1m jsonl. Returns minutes and symbol -> minute -> bar."""
    minutes: list[str] = []
    by_sym: dict[str, dict] = {}
    if not bars_path.exists():
        return minutes, by_sym
    seen = set()
    with bars_path.open() as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except Exception:
                continue
            m = row.get("m")
            if not m or (through and m > through[:5]):
                continue
            if m not in seen:
                seen.add(m)
                minutes.append(m)
            for sym, bar in (row.get("s") or {}).items():
                by_sym.setdefault(sym, {})[m] = bar
    minutes.sort()
    return minutes, by_sym


def series_for(symbol: str, minutes: list[str], today: dict, tf: str, history: list[dict], session: str) -> list[dict]:
    if tf == "1d":
        intra = resample(minutes, today, 15)
        if not intra:
            return list(history)
        bar = _row(
            session,
            intra[0]["o"], max(r["h"] for r in intra), min(r["l"] for r in intra), intra[-1]["c"],
        )
        return list(history) + [bar]
    bucket = 15 if tf == "15m" else 60
    intra = resample(minutes, today, bucket)
    for row in intra:
        row["t"] = f"{session} {row['t']}"
    return list(history) + intra


def prior_intraday(live_dir: Path, session: str, tf: str, data_root: Path, keep: int = 12) -> dict[str, list[dict]]:
    """Resampled bars from earlier sessions, cached so a tick only reads today.

    Daily candles are a different timeframe and are not mixed in here. Twelve
    sessions is enough for a swing of length 15 on both 15m and 1h.
    """
    if not live_dir.exists():
        return {}
    files = sorted(p for p in live_dir.glob("bars_1m_*.jsonl") if p.name < f"bars_1m_{session}.jsonl")
    files = files[-keep:]
    key = "|".join(p.name for p in files) + f"|{tf}"
    cache_path = data_root / "scan" / f"history_{tf}.json"
    try:
        cached = json.loads(cache_path.read_text())
        if cached.get("key") == key and isinstance(cached.get("symbols"), dict):
            return cached["symbols"]
    except Exception:
        pass
    bucket = 15 if tf == "15m" else 60
    symbols: dict[str, list[dict]] = {}
    for path in files:
        day = path.name[len("bars_1m_"):-len(".jsonl")]
        minutes, by_sym = load_symbol_minutes(path, None)
        for sym, bars in by_sym.items():
            rows = resample(minutes, bars, bucket)
            for row in rows:
                row["t"] = f"{day} {row['t']}"
            symbols.setdefault(sym, []).extend(rows)
    for sym, rows in symbols.items():
        symbols[sym] = rows[-160:]
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(json.dumps({"key": key, "symbols": symbols}))
    except Exception:
        pass
    return symbols
