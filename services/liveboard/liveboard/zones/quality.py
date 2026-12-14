"""Informational zone tags. Nothing in the trade rule reads this module.

A fresh zone was formed within the last three 5-minute bars and has not been
traded into yet. Width is the band in average-range units and as a percent of
price. Impulse is the size of the move that created the zone, in those same
average-range units. VWAP is the session typical-price VWAP of the 5-minute
bars up to the idea. Time buckets split the cash session at 10:00, 11:30 and
14:30. Tags are stored so a later report can group them. They do not accept
or reject an idea.
"""

from __future__ import annotations

from ..engine import r2

# A retest on the bar the zone formed, or on one of the next three bars, with
# no earlier touch, is fresh. Older than that, or already touched, is old.
FRESH_MAX_BARS = 3

# Reporting bins only. They are not filters.
WIDTH_THIN = 0.5
WIDTH_MID = 1.5
IMPULSE_MID = 2.5
IMPULSE_LARGE = 5.0


def _hhmm(t: str | None) -> str:
    t = str(t or "").strip()
    if len(t) == 4 and t.isdigit():
        t = t[:2] + ":" + t[2:]
    return t[:5]


def time_bucket(t: str | None) -> str | None:
    """open before 10:00, morning until 11:30, midday until 14:30, then late."""
    clock = _hhmm(t)
    if len(clock) < 5 or ":" not in clock:
        return None
    if clock < "10:00":
        return "open"
    if clock < "11:30":
        return "morning"
    if clock < "14:30":
        return "midday"
    return "late"


def width_bucket(width_atr) -> str:
    if width_atr is None:
        return "unknown"
    if width_atr < WIDTH_THIN:
        return "thin"
    if width_atr <= WIDTH_MID:
        return "mid"
    return "wide"


def impulse_bucket(impulse) -> str:
    if impulse is None:
        return "unknown"
    if impulse < IMPULSE_MID:
        return "small"
    if impulse < IMPULSE_LARGE:
        return "mid"
    return "large"


def formed_time(zone: dict | None) -> str:
    if not zone:
        return ""
    return _hhmm(zone.get("formed_t") or zone.get("break_t") or zone.get("t"))


def session_vwap(candles: list[dict] | None, asof: str | None) -> float | None:
    """Volume-weighted typical price of 5-minute bars up to and including `asof`."""
    if not candles:
        return None
    cap = _hhmm(asof) if asof else None
    pv = vv = 0.0
    for candle in candles:
        t = _hhmm(candle.get("t"))
        if cap and t and t > cap:
            break
        vol = candle.get("v") or 0
        try:
            vol = float(vol)
        except (TypeError, ValueError):
            continue
        if vol <= 0:
            continue
        h, lo, cl = candle.get("h"), candle.get("l"), candle.get("c")
        if h is None or lo is None or cl is None:
            continue
        pv += (float(h) + float(lo) + float(cl)) / 3.0 * vol
        vv += vol
    if vv <= 0:
        return None
    return pv / vv


def vwap_side(price, vwap) -> str | None:
    """Where price sits relative to VWAP: above, below, or at."""
    if price is None or vwap is None:
        return None
    try:
        price = float(price)
        vwap = float(vwap)
    except (TypeError, ValueError):
        return None
    tol = max(1e-9, abs(vwap) * 1e-9)
    if abs(price - vwap) <= tol:
        return "at"
    return "above" if price > vwap else "below"


def bars_since(candles: list[dict] | None, formed: str, asof: str | None) -> int:
    """5-minute bars after the zone formed, up to and including the as-of bar."""
    formed = _hhmm(formed)
    asof = _hhmm(asof)
    if not formed or not asof or not candles:
        return 0
    return sum(1 for c in candles if formed < _hhmm(c.get("t")) <= asof)


def touched_before(candles: list[dict] | None, zone: dict, formed: str, asof: str | None) -> bool:
    """A bar after the zone formed and before the as-of bar traded into the band."""
    top, bottom = zone.get("top"), zone.get("bottom")
    formed = _hhmm(formed)
    asof = _hhmm(asof) if asof else ""
    if top is None or bottom is None or not formed or not candles:
        return False
    for candle in candles:
        t = _hhmm(candle.get("t"))
        if not t or t <= formed or (asof and t >= asof):
            continue
        h, lo = candle.get("h"), candle.get("l")
        if h is None or lo is None:
            continue
        if float(lo) <= float(top) and float(h) >= float(bottom):
            return True
    return False


def zone_quality(zone: dict | None, candles: list[dict] | None, avg_range, price,
                 asof_bar: str | None, clock: str | None = None) -> dict | None:
    """Tags for one zone at one moment. `asof_bar` is the 5-minute label. `clock` is the knowable time."""
    if not zone or zone.get("top") is None or zone.get("bottom") is None:
        return None
    formed = formed_time(zone)
    asof = _hhmm(asof_bar)
    since = bars_since(candles, formed, asof)
    touched = touched_before(candles, zone, formed, asof)
    fresh = since <= FRESH_MAX_BARS and not touched
    width = float(zone["top"]) - float(zone["bottom"])
    width_atr = None
    if avg_range and float(avg_range) > 0:
        width_atr = width / float(avg_range)
    width_pct = None
    if price not in (None, 0):
        width_pct = width / abs(float(price)) * 100.0
    impulse = zone.get("impulse")
    try:
        impulse = None if impulse is None else float(impulse)
    except (TypeError, ValueError):
        impulse = None
    vwap = session_vwap(candles, asof)
    return {
        "age": "fresh" if fresh else "old",
        "bars_since": since,
        "touched_before": touched,
        "width_atr": width_atr,
        "width_pct": width_pct,
        "impulse": impulse,
        "vwap": vwap,
        "vwap_side": vwap_side(price, vwap),
        "time_bucket": time_bucket(clock or asof),
    }


def public_quality(q: dict | None) -> dict | None:
    if not q:
        return None
    return {
        "age": q.get("age"),
        "bars_since": q.get("bars_since"),
        "touched_before": bool(q.get("touched_before")),
        "width_atr": r2(q.get("width_atr"), 2),
        "width_pct": r2(q.get("width_pct"), 3),
        "impulse": r2(q.get("impulse"), 2),
        "vwap_side": q.get("vwap_side"),
        "time_bucket": q.get("time_bucket"),
    }
