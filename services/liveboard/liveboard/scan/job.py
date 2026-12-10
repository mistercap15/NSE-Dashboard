"""Build SMC and pattern snapshots from the recorder's 1-minute file.

The API only reads the JSON this writes. A systemd timer runs it, so a scan
never shares the request that serves /api/board.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from ..engine import now_ist, r2
from . import history
from .bars import daily_history, load_symbol_minutes, prior_intraday, series_for
from .patterns import scan_patterns
from .setups import MAX_DIST_ATR, SWEEP_WINDOW, find_setups

TFS = ("15m", "1h", "1d")
STALE = {"15m": 20, "1h": 70, "1d": 480}


def _universe(root: Path) -> list[str]:
    path = root / "universe.json"
    try:
        raw = json.loads(path.read_text())
    except Exception:
        return []
    if isinstance(raw, dict) and raw.get("instruments"):
        return [r["symbol"] for r in raw["instruments"] if r.get("symbol")]
    if isinstance(raw, dict) and raw.get("symbols"):
        return list(raw["symbols"])
    return []


def _ist(when=None) -> str:
    when = when or now_ist()
    return when.isoformat(timespec="seconds")


def scan_session(livefeed: Path, data_root: Path, session: str, tf: str, through: str | None = None,
                 swing_len: int = 15, symbols: list[str] | None = None) -> dict:
    t0 = time.perf_counter()
    minutes, by_sym = load_symbol_minutes(livefeed / "live" / f"bars_1m_{session}.jsonl", through)
    names = symbols or _universe(livefeed) or sorted(by_sym)
    cache = livefeed / "cache" / "daily"
    prior = {} if tf == "1d" else prior_intraday(livefeed / "live", session, tf, data_root)
    setups = []
    hits = []
    stages: dict = {}
    with_history = 0
    for sym in names:
        today = by_sym.get(sym) or {}
        recorder = daily_history(cache, sym, session) if tf == "1d" else list(prior.get(sym) or [])
        long_rows = history.load(data_root, tf, sym)
        if long_rows:
            with_history += 1
            if tf == "1d":
                deep = history.merge_daily(long_rows, recorder, session)
            else:
                deep = history.merge_intraday(long_rows, recorder, session)
        else:
            deep = recorder
        rows = series_for(sym, minutes, today, tf, deep, session)
        if len(rows) < 8:
            continue
        for row in find_setups(sym, rows, swing_len=swing_len, stats=stages):
            row["timeframe"] = tf
            setups.append(row)
        # Patterns keep the recorder-only series they were tuned on.
        short = series_for(sym, minutes, today, tf, recorder, session) if long_rows else rows
        for hit in scan_patterns(sym, short):
            hits.append(hit)
    setups.sort(key=lambda r: (0 if r["status"] == "ready" else 1, 1 if r["counter_edge"] else 0, -(r.get("score") or 0)))
    generated = _ist()
    asof = f"{session}T{(through or (minutes[-1] if minutes else '15:29'))}:00+05:30"
    counts = {"ready": 0, "watch": 0, "active": 0, "closed": 0}
    for row in setups:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    smc = {
        "version": 1,
        "asof": asof,
        "tf": tf,
        "generated": generated,
        "stale_after_min": STALE[tf],
        "universe": len(names),
        "counts": counts,
        "rules": {"swing_len": swing_len, "min_rr": 1.2, "source": "livefeed-1m", "sweep_window_bars": SWEEP_WINDOW, "max_dist_atr": MAX_DIST_ATR},
        "runtime_s": r2(time.perf_counter() - t0, 2),
        "stages": stages,
        "history": {"symbols_with_long_history": with_history, "fetched": (history.meta(data_root, tf) or {}).get("fetched")},
        "setups": setups,
    }
    patterns = {
        "asof": asof,
        "tf": tf,
        "session_in_progress": bool(through and through < "15:30"),
        "generated": generated,
        "universe": len(names),
        "n_hits": len(hits),
        "runtime_s": smc["runtime_s"],
        "stale_after_min": STALE[tf],
        "filters": None,
        "hits": hits,
        "sources": {"bars": "livefeed-1m", "history": "cache/daily"},
        "rejected_n": None,
        "publish_note": None,
    }
    return {"smc": smc, "patterns": patterns}


def write_scan(data_root: Path, tf: str, payload: dict) -> None:
    out = data_root / "scan"
    out.mkdir(parents=True, exist_ok=True)
    for kind in ("smc", "patterns"):
        path = out / f"{kind}_{tf}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload[kind]))
        tmp.replace(path)


def read_scan(data_root: Path, kind: str, tf: str) -> dict | None:
    path = data_root / "scan" / f"{kind}_{tf}.json"
    if not path.exists():
        return None
    try:
        body = json.loads(path.read_text())
    except Exception:
        return None
    if isinstance(body, dict):
        body.setdefault("tf", tf)
    return body


def is_holiday(livefeed: Path, day: str) -> bool:
    path = livefeed / "holidays.json"
    if not path.exists():
        return False
    try:
        raw = json.loads(path.read_text())
    except Exception:
        return False
    days = raw.get("holidays") if isinstance(raw, dict) else raw
    return isinstance(days, list) and day in days


def due(now, tf: str) -> bool:
    """15m every quarter hour, 1h on the first quarter, 1d from 15:30."""
    if now.weekday() >= 5:
        return False
    minute = now.hour * 60 + now.minute
    if minute < 9 * 60 + 30 or minute > 15 * 60 + 50:
        return False
    if tf == "15m":
        return True
    if tf == "1h":
        return now.minute < 20
    return minute >= 15 * 60 + 30
