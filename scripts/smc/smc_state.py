#!/usr/bin/env python3
"""Trade-state machine for SMC long setups.

Statuses:
  watch, ready, triggered, stopped, target_hit, invalidated

Closed statuses (stopped / target_hit / invalidated) stay in the payload
for KEEP_TRADING_DAYS weekdays, then drop.
"""
from __future__ import annotations

import datetime as dt
from copy import deepcopy

WATCH_RAW = {"Watch", "Watch (approaching)", "watch"}
READY_RAW = {"Ready now", "ready"}
CLOSED = {"stopped", "target_hit", "invalidated"}
LIVE = {"ready", "triggered"}
KEEP_TRADING_DAYS = 10
STALE_AFTER_MIN = 90
VERSION = 1

STATUS_LABEL = {
    "watch": "Watch",
    "ready": "Ready",
    "triggered": "Triggered",
    "stopped": "Stopped",
    "target_hit": "Target hit",
    "invalidated": "Invalidated",
}

STATUS_ORDER = {
    "ready": 0,
    "watch": 1,
    "triggered": 2,
    "stopped": 3,
    "target_hit": 4,
    "invalidated": 5,
}


def setup_id(s: dict) -> str:
    born = s.get("zone_born") or "na"
    return f"{s['symbol']}:{s['zone_type']}:{s['zone_low']}:{s['zone_high']}:{born}"


def map_raw_status(raw: str | None) -> str:
    if raw in READY_RAW:
        return "ready"
    return "watch"


def trading_days_between(start: dt.date, end: dt.date, holidays: set[str] | None = None) -> int:
    """Inclusive-exclusive weekday count from start to end, skipping holidays (YYYY-MM-DD)."""
    if end <= start:
        return 0
    holidays = holidays or set()
    n = 0
    d = start
    one = dt.timedelta(days=1)
    while d < end:
        d += one
        if d.weekday() < 5 and d.isoformat() not in holidays:
            n += 1
    return n


def _as_date(value) -> dt.date | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    s = str(value)[:10]
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        return None


def _chart_url(symbol: str) -> str:
    return f"https://www.tradingview.com/chart/?symbol=NSE:{symbol}"


def _lock_levels(dst: dict, src: dict) -> None:
    """Keep the levels that were current when the trade became live."""
    for k in ("zone_type", "zone_low", "zone_high", "zone_born", "entry_ref", "trigger",
              "stop", "risk_pct", "t1", "t1_basis", "t2", "t2_basis", "rr_t1", "rr_t2",
              "lot", "lot_notional", "risk_per_lot"):
        if src.get(k) is not None:
            dst[k] = src[k]


def _apply_prices(row: dict, prices: dict | None) -> None:
    if not prices:
        return
    px = prices.get(row["symbol"])
    if not px:
        return
    if px.get("close") is not None:
        row["close"] = px["close"]
    if px.get("high") is not None:
        row["bar_high"] = px["high"]
    if px.get("low") is not None:
        row["bar_low"] = px["low"]
    if px.get("date"):
        row["date"] = px["date"]


def _hit_stop(row: dict) -> bool:
    low, stop = row.get("bar_low"), row.get("stop")
    return low is not None and stop is not None and float(low) <= float(stop)


def _hit_target(row: dict) -> str | None:
    high = row.get("bar_high")
    if high is None:
        return None
    high = float(high)
    t2, t1 = row.get("t2"), row.get("t1")
    if t2 is not None and high >= float(t2):
        return "t2"
    if t1 is not None and high >= float(t1):
        return "t1"
    return None


def _left_zone_up(row: dict) -> bool:
    close, top = row.get("close"), row.get("zone_high")
    return close is not None and top is not None and float(close) > float(top)


def decide_status(prev: dict | None, raw_status: str | None, row: dict) -> tuple[str, str | None]:
    """Return (status, target_reached or None). prev is the previous published setup, if any."""
    mapped = map_raw_status(raw_status)
    prev_status = prev["status"] if prev else None

    if prev_status in CLOSED:
        return prev_status, prev.get("target_reached")

    if _hit_stop(row) and (prev_status in LIVE or mapped == "ready" or prev_status is None and mapped == "ready"):
        # Only stop out a live or just-ready trade, not a mere watch that never triggered.
        if prev_status in LIVE or mapped == "ready":
            return "stopped", prev.get("target_reached") if prev else None

    reached = _hit_target(row)
    if reached and (prev_status in LIVE or mapped == "ready"):
        return "target_hit", reached

    if prev_status == "triggered":
        return "triggered", None

    if prev_status == "ready" or mapped == "ready":
        if mapped != "ready" and _left_zone_up(row):
            return "triggered", None
        if mapped == "ready":
            return "ready", None
        # Was ready, no longer qualifies as ready, and did not leave the zone upward:
        # fall through — caller may mark invalidated if it dropped off the scan.

    return mapped, None


def _to_app_setup(src: dict, status: str, now_iso: str, prev: dict | None,
                  target_reached: str | None, qualified: bool) -> dict:
    first_seen = (prev or {}).get("first_seen") or now_iso
    closed_at = (prev or {}).get("closed_at")
    closed_reason = (prev or {}).get("closed_reason")
    if status in CLOSED and not closed_at:
        closed_at = now_iso
        closed_reason = status

    label = STATUS_LABEL[status]
    if status == "watch" and src.get("status") == "Watch (approaching)":
        label = "Watch (approaching)"

    row = {
        "id": src.get("id") or setup_id(src),
        "symbol": src["symbol"],
        "status": status,
        "status_label": label,
        "zone_type": src.get("zone_type"),
        "zone_low": src.get("zone_low"),
        "zone_high": src.get("zone_high"),
        "zone_born": src.get("zone_born"),
        "entry_ref": src.get("entry_ref"),
        "trigger": src.get("trigger") if src.get("trigger") is not None else src.get("zone_high"),
        "in_zone": bool(src.get("in_zone")),
        "stop": src.get("stop"),
        "risk_pct": src.get("risk_pct"),
        "t1": src.get("t1"),
        "t1_basis": src.get("t1_basis"),
        "t2": src.get("t2"),
        "t2_basis": src.get("t2_basis"),
        "rr_t1": src.get("rr_t1"),
        "rr_t2": src.get("rr_t2"),
        "lot": src.get("lot"),
        "lot_notional": src.get("lot_notional"),
        "risk_per_lot": src.get("risk_per_lot"),
        "close": src.get("close"),
        "bar_high": src.get("bar_high"),
        "bar_low": src.get("bar_low"),
        "why": list(src.get("why") or []),
        "score": src.get("score"),
        "timeframe": src.get("timeframe") or "1D (1h confirm)",
        "swing_trend": src.get("swing_trend"),
        "internal_trend": src.get("internal_trend"),
        "pd_zone": src.get("pd_zone"),
        "h1": src.get("h1"),
        "chart_url": src.get("chart_url") or _chart_url(src["symbol"]),
        "first_seen": first_seen,
        "updated": now_iso,
        "closed_at": closed_at,
        "closed_reason": closed_reason,
        "target_reached": target_reached,
        "qualified": qualified,
        "date": src.get("date"),
        "atr": src.get("atr"),
        "atr_pct": src.get("atr_pct"),
        "dist_atr": src.get("dist_atr"),
        "approaching": src.get("status") == "Watch (approaching)",
    }
    return row


def merge_state(previous: dict | None, scan: dict, now: dt.datetime | None = None,
                holidays: set[str] | None = None) -> dict:
    """Combine a fresh scanner result with the last published payload."""
    now = now or dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))
    now_iso = now.isoformat(timespec="seconds")
    today = now.date() if isinstance(now, dt.datetime) else now

    prev_setups = {s["id"]: s for s in (previous or {}).get("setups") or [] if s.get("id")}
    prices = scan.get("prices") or {}
    out_rows: list[dict] = []
    seen_ids: set[str] = set()

    for raw in scan.get("setups") or []:
        sid = setup_id(raw)
        raw = dict(raw, id=sid, trigger=raw.get("trigger") if raw.get("trigger") is not None else raw.get("zone_high"))
        prev = prev_setups.get(sid)
        if prev and prev.get("status") in LIVE:
            # Freeze the original live levels; still take fresh prices / why / h1.
            frozen = deepcopy(prev)
            frozen.update({k: raw[k] for k in ("close", "bar_high", "bar_low", "date", "why", "h1",
                                                "in_zone", "score", "swing_trend", "internal_trend",
                                                "pd_zone", "dist_atr") if k in raw})
            _apply_prices(frozen, prices)
            status, reached = decide_status(prev, raw.get("status"), frozen)
            if status not in CLOSED:
                # Still qualified — keep live or watch/ready.
                pass
            row = _to_app_setup(frozen if status in CLOSED or prev.get("status") in LIVE else raw,
                                status, now_iso, prev, reached, qualified=True)
            if status in LIVE or status == "ready":
                _lock_levels(row, prev if prev.get("status") in LIVE else raw)
            out_rows.append(row)
        elif prev and prev.get("status") in CLOSED:
            # Same zone still prints on the scan; keep the closed record.
            row = deepcopy(prev)
            row["updated"] = now_iso
            out_rows.append(row)
        else:
            _apply_prices(raw, prices)
            status, reached = decide_status(prev, raw.get("status"), raw)
            out_rows.append(_to_app_setup(raw, status, now_iso, prev, reached, qualified=True))
        seen_ids.add(sid)

    # Previous live / closed setups that did not print on this scan.
    for sid, prev in prev_setups.items():
        if sid in seen_ids:
            continue
        row = deepcopy(prev)
        _apply_prices(row, prices)
        if prev["status"] in LIVE or prev["status"] == "ready":
            status, reached = decide_status(prev, None, row)
            if status == "watch" or status is None or (status == "watch" and prev["status"] in LIVE):
                # No longer on the qualified list.
                if prev["status"] == "triggered":
                    # Stay in the trade until stop or target, using frozen levels.
                    status = "triggered"
                    reached = _hit_target(row) or None
                    if _hit_stop(row):
                        status, reached = "stopped", reached
                    elif reached:
                        status = "target_hit"
                elif prev["status"] == "ready" and _left_zone_up(row):
                    status = "triggered"
                    if _hit_stop(row):
                        status = "stopped"
                    elif _hit_target(row):
                        status, reached = "target_hit", _hit_target(row)
                else:
                    status = "invalidated"
            out_rows.append(_to_app_setup(row, status, now_iso, prev, reached, qualified=False))
        elif prev["status"] in CLOSED:
            out_rows.append(row)
        elif prev["status"] == "watch":
            out_rows.append(_to_app_setup(row, "invalidated", now_iso, prev, None, qualified=False))

    kept = []
    for row in out_rows:
        if row["status"] in CLOSED:
            closed_day = _as_date(row.get("closed_at")) or today
            if trading_days_between(closed_day, today, holidays) >= KEEP_TRADING_DAYS:
                continue
        kept.append(row)

    kept.sort(key=lambda r: (STATUS_ORDER.get(r["status"], 9), -(r.get("score") or 0), r["symbol"]))

    counts = {k: 0 for k in ("ready", "watch", "active", "closed")}
    for r in kept:
        if r["status"] == "ready":
            counts["ready"] += 1
        elif r["status"] == "watch":
            counts["watch"] += 1
        elif r["status"] == "triggered":
            counts["active"] += 1
        else:
            counts["closed"] += 1

    return {
        "version": VERSION,
        "asof": scan.get("asof"),
        "generated": scan.get("generated") or now_iso,
        "stale_after_min": STALE_AFTER_MIN,
        "universe": scan.get("universe"),
        "counts": counts,
        "rules": scan.get("rules"),
        "sources": scan.get("sources"),
        "runtime_s": scan.get("runtime_s"),
        "setups": kept,
    }
