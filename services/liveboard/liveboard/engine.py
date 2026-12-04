"""Live Board engine: ranking, OI tags, VWAP, flow paths and symbol detail.

Pure functions over "frames". A frame is the per-symbol state at one minute:
  sym -> {ltp, open, high, low, atp, fut_ltp, oi, prev_oi, prev_close, adr}
plus index values. Frames come from the replay dataset (weekend/demo) or from the
recorder's live/state.json + live/bars_1m_<date>.jsonl (live sessions).
"""
from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
CHOP_EFFICIENCY = 0.40
MARKET_OPEN = dt.time(9, 15)
MARKET_CLOSE = dt.time(15, 30)


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def r2(x, n=2):
    if x is None:
        return None
    try:
        if isinstance(x, float) and (math.isnan(x) or math.isinf(x)):
            return None
        return round(x, n)
    except Exception:
        return None


def oi_tag(price_chg, oi_chg):
    if oi_chg is None or price_chg is None:
        return None
    if price_chg > 0 and oi_chg > 0:
        return "long buildup"
    if price_chg < 0 and oi_chg > 0:
        return "short buildup"
    if price_chg > 0 and oi_chg < 0:
        return "short covering"
    if price_chg < 0 and oi_chg < 0:
        return "long unwinding"
    return "neutral"


def session_minutes() -> list[str]:
    out = []
    h, m = 9, 15
    while (h, m) <= (15, 29):
        out.append(f"{h:02d}:{m:02d}")
        m += 1
        if m == 60:
            h, m = h + 1, 0
    return out


SESSION_MINUTES = session_minutes()
MIN_INDEX = {m: i for i, m in enumerate(SESSION_MINUTES)}


def market_state(now: dt.datetime, holiday: bool = False) -> str:
    if now.weekday() >= 5 or holiday:
        return "closed"
    t = now.time()
    if dt.time(9, 0) <= t < MARKET_OPEN:
        return "pre_open"
    if MARKET_OPEN <= t <= MARKET_CLOSE:
        return "open"
    return "closed"


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------

def rank_rows(frame: dict[str, dict], sectors: dict[str, str]) -> tuple[list[dict], list[dict], list[dict]]:
    ranked, chopped, skipped = [], [], []
    for sym, s in frame.items():
        ltp, op, adr = s.get("ltp"), s.get("open"), s.get("adr")
        if ltp is None or not op or not adr or adr <= 0:
            skipped.append({"symbol": sym, "reason": "missing ltp/open/adr"})
            continue
        move = ltp - op
        strength = move / adr
        hi = s.get("high") if s.get("high") is not None else max(ltp, op)
        lo = s.get("low") if s.get("low") is not None else min(ltp, op)
        hi, lo = max(hi, ltp, op), min(lo, ltp, op)
        rng = hi - lo
        eff = abs(move) / rng if rng > 0 else 1.0
        oi0, oi1 = s.get("prev_oi"), s.get("oi")
        oi_chg = (oi1 - oi0) if (oi0 is not None and oi1 is not None) else None
        pc = s.get("prev_close")
        atp = s.get("atp")
        fut = s.get("fut_ltp")
        row = {
            "symbol": sym,
            "sector": sectors.get(sym),
            "ltp": r2(ltp),
            "open": r2(op),
            "prev_close": r2(pc),
            "change_pct": r2(move / op * 100, 3),
            "day_change_pct": r2((ltp - pc) / pc * 100, 3) if pc else None,
            "strength": r2(strength, 3),
            "efficiency": r2(eff, 3),
            "choppy": bool(rng > 0 and eff < CHOP_EFFICIENCY),
            "day_high": r2(hi),
            "day_low": r2(lo),
            "vwap": r2(atp),
            "vwap_pos": (None if not atp else ("above" if ltp > atp else ("below" if ltp < atp else "at"))),
            "oi": oi1,
            "prev_oi": oi0,
            "oi_chg": r2(oi_chg, 0),
            "oi_chg_pct": r2(oi_chg / oi0 * 100, 2) if (oi_chg is not None and oi0) else None,
            "oi_tag": oi_tag(move, oi_chg),
            "fut_ltp": r2(fut),
            "fut_premium": r2(fut - ltp) if (fut is not None and ltp is not None) else None,
        }
        (chopped if row["choppy"] else ranked).append(row)
    ranked.sort(key=lambda x: x["strength"], reverse=True)
    return ranked, chopped, skipped


def split_sides(ranked: list[dict], n: int = 20) -> tuple[list[dict], list[dict]]:
    bull = [r for r in ranked if r["strength"] > 0][:n]
    bear = [r for r in reversed(ranked) if r["strength"] < 0][:n]
    return bull, bear


def with_rank(rows: list[dict]) -> list[dict]:
    out = []
    for i, r in enumerate(rows, 1):
        d = dict(r)
        d["rank"] = i
        out.append(d)
    return out
