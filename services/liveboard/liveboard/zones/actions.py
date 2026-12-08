"""One plain-English row per top-10 name, cached for the current minute.

WAIT      price is more than 0.3 ADR from both the pullback zone and the deep zone,
          or it is before 09:45 (zones still forming)
WATCH     within 0.3 ADR of a zone that has a valid plan (RR >= 1.2): place the limit
ENTER     price is within 0.05 ADR of the entry and not through the stop
IN_TRADE  a limit from this session has filled and is still open
AVOID     zone broken, reward:risk under 1.2, or after 14:30 for a new entry
"""

from __future__ import annotations

from ..engine import r2, rank_rows, split_sides
from .detect import analyze
from .service import base_zones
from .signals import SIGNAL_CONFIG, _hhmm, _targets, load_pack

APPROACH_ADR = 0.3
TOUCH_ADR = 0.05
NEW_ENTRY_FROM = "09:45"
NEW_ENTRY_UNTIL = "14:30"

_CACHE: dict[tuple, dict] = {}


def _px(n) -> str:
    if n is None:
        return "—"
    if abs(n - round(n)) < 0.005:
        return str(int(round(n)))
    return f"{n:.2f}"


def _levels(plan: dict) -> str:
    rr = plan.get("rr")
    rr_txt = "" if rr is None else f" ({rr:.1f}R)"
    return f"{_px(plan.get('entry'))}, stop {_px(plan.get('stop'))}, target {_px(plan.get('target'))}{rr_txt}"


def _plan_for(det: dict, side: str, zone: dict | None, adr: float | None) -> dict | None:
    if not zone:
        return None
    cfg = SIGNAL_CONFIG
    buf = float(cfg["stop_buffer_adr"]) * float(adr) if adr and adr > 0 else 0.0
    if buf <= 0:
        avg = det.get("avg_range") or 0.0
        buf = 0.15 * avg if avg else 0.0
    if side == "bullish":
        entry, stop = zone["top"], zone["bottom"] - buf
        risk = entry - stop
    else:
        entry, stop = zone["bottom"], zone["top"] + buf
        risk = stop - entry
    if risk <= 0:
        return None
    target = _targets(det, det.get("candles") or [], side, entry)
    if not target:
        return None
    reward = (target["price"] - entry) if side == "bullish" else (entry - target["price"])
    if reward <= 0:
        return None
    return {
        "entry": entry,
        "stop": stop,
        "target": target["price"],
        "rr": reward / risk,
        "valid_until": "14:30",
    }


def _grade(det: dict, side: str) -> str | None:
    structs = [e for e in det.get("structure") or [] if e.get("side") == side]
    if not structs:
        return None
    bos = structs[-1]
    swept = any(
        lv.get("swept") and lv.get("side") == ("sell" if side == "bullish" else "buy")
        and (lv.get("swept_at") or "") <= bos["t"]
        for lv in det.get("liquidity") or []
    )
    return "A" if swept else "B"


def _band(z: dict | None) -> dict | None:
    if not z:
        return None
    return {"top": r2(z["top"]), "bottom": r2(z["bottom"])}


def _public_plan(plan: dict | None) -> dict | None:
    if not plan:
        return None
    return {
        "entry": r2(plan.get("entry")),
        "stop": r2(plan.get("stop")),
        "target": r2(plan.get("target")),
        "rr": r2(plan.get("rr"), 2),
        "valid_until": plan.get("valid_until") or "14:30",
    }


def _zone_gap(trade_side: str, ltp: float, zone: dict) -> float:
    """Distance from price to the zone. 0 when price is inside the band."""
    if zone["bottom"] <= ltp <= zone["top"]:
        return 0.0
    return min(abs(ltp - zone["top"]), abs(ltp - zone["bottom"]))


def _broken(det: dict, engine_side: str, ltp: float | None) -> bool:
    """A close through the far side of a zone of this direction, with nothing left active."""
    if ltp is None:
        return False
    active = False
    broke = False
    for z in list(det.get("order_blocks") or []) + list(det.get("fvgs") or []):
        if z.get("side") != engine_side:
            continue
        dead = z.get("invalidated") or z.get("filled") or z.get("mitigated")
        if not dead:
            active = True
            continue
        if engine_side == "bullish" and ltp < z.get("bottom", ltp):
            broke = True
        if engine_side == "bearish" and ltp > z.get("top", ltp):
            broke = True
    return broke and not active


def _distances(ltp, adr, entry):
    dist_pct = None
    dist_adr = None
    if ltp not in (None, 0) and entry is not None:
        dist_pct = abs(ltp - entry) / abs(ltp) * 100.0
    if adr and entry is not None and adr > 0 and ltp is not None:
        dist_adr = abs(ltp - entry) / adr
    return r2(dist_pct, 2), r2(dist_adr, 2)


def decide(now: str, trade_side: str, ltp: float | None, adr: float | None,
           pullback: dict | None, deep: dict | None, plan: dict | None,
           broken: bool, open_trade: dict | None) -> tuple[str, str, dict | None]:
    """Return state, reason, and the plan to publish (or null)."""
    now = _hhmm(now)
    if now < NEW_ENTRY_FROM:
        return "WAIT", "Zones still forming", None
    if open_trade and open_trade.get("status") == "filled":
        entry, stop = open_trade.get("entry"), open_trade.get("stop")
        pnl = None
        if ltp is not None and entry not in (None,) and stop not in (None,) and entry != stop:
            risk = (entry - stop) if trade_side == "long" else (stop - entry)
            move = (ltp - entry) if trade_side == "long" else (entry - ltp)
            if risk:
                pnl = move / risk
        reason = "In trade" if pnl is None else f"In trade: {pnl:+.1f}R"
        live = {
            "entry": entry, "stop": stop, "target": open_trade.get("target"),
            "rr": open_trade.get("rr"), "valid_until": "15:15",
        }
        return "IN_TRADE", reason, live
    if now >= NEW_ENTRY_UNTIL:
        return "AVOID", "No new entries after 14:30", None
    if broken:
        return "AVOID", "Zone broken", None
    if ltp is None or not adr or adr <= 0:
        return "WAIT", "Waiting for a price and an ADR", None
    zones = [z for z in (pullback, deep) if z]
    if not zones:
        return "WAIT", "No active zone in the trade direction", None
    reach = APPROACH_ADR * adr
    nearest = min(_zone_gap(trade_side, ltp, z) for z in zones)
    planned = None if not plan else plan.get("zone")
    planned_gap = _zone_gap(trade_side, ltp, planned) if planned is not None else None
    # No tag: the tests (and a plan built for the nearest zone) judge distance to entry's zone via `nearest`.
    close_to_plan = (planned_gap is None and nearest <= reach) or (planned_gap is not None and planned_gap <= reach)
    if nearest > reach and not close_to_plan:
        shown = plan if plan and plan.get("rr", 0) >= 1.2 else None
        return "WAIT", f"Price is {nearest / adr:.1f} ADR from the zones", shown
    if planned_gap is not None and planned_gap > reach:
        return "AVOID", "No valid plan", None
    if plan is None or plan.get("rr") is None or plan["rr"] < 1.2:
        why = "Reward:risk below 1.2" if plan and plan.get("rr") is not None else "No valid plan"
        return "AVOID", why, None
    entry, stop = plan["entry"], plan["stop"]
    if trade_side == "long" and ltp <= stop:
        return "AVOID", "Price is through the stop", None
    if trade_side == "short" and ltp >= stop:
        return "AVOID", "Price is through the stop", None
    if abs(ltp - entry) <= TOUCH_ADR * adr:
        return "ENTER", f"Price is at the limit {_levels(plan)}", plan
    return "WATCH", f"Place a limit at {_levels(plan)}", plan


def _active_side_zones(det: dict, side: str) -> list[dict]:
    out = []
    for z in det.get("order_blocks") or []:
        if z.get("side") == side and not z.get("mitigated") and not z.get("invalidated"):
            out.append({"kind": "order_block", "t": z["t"], "top": z["top"], "bottom": z["bottom"]})
    for z in det.get("fvgs") or []:
        if z.get("side") == side and not z.get("filled"):
            out.append({"kind": "fvg", "t": z["t"], "top": z["top"], "bottom": z["bottom"]})
    return out


def _nearest_side(zones: list[dict], ltp: float | None) -> dict | None:
    if ltp is None or not zones:
        return None
    def dist(z):
        if z["bottom"] <= ltp <= z["top"]:
            return 0.0
        return min(abs(ltp - z["top"]), abs(ltp - z["bottom"]))
    return min(zones, key=dist)


def _tag(plan: dict | None, zone: dict | None) -> dict | None:
    if not plan:
        return None
    out = dict(plan)
    out["zone"] = zone
    return out


def choose_plan(det: dict, trade_side: str, ltp: float | None, adr: float | None,
                pullback: dict | None, deep: dict | None) -> tuple[dict | None, str | None]:
    """Plan off the pullback zone when price can reach it. Otherwise the deep zone.

    A plan is only actionable when its own zone is within 0.3 ADR. A far deep
    zone is not a WATCH just because a nearer zone happens to be close.
    """
    engine_side = "bullish" if trade_side == "long" else "bearish"
    pull_plan = _tag(_plan_for(det, engine_side, pullback, adr), pullback)
    deep_plan = _tag(_plan_for(det, engine_side, deep, adr), deep)
    grade = _grade(det, engine_side)
    reach = (APPROACH_ADR * adr) if adr and adr > 0 else None

    def reachable(zone) -> bool:
        if not zone or ltp is None:
            return False
        if reach is None:
            return True
        return _zone_gap(trade_side, ltp, zone) <= reach

    # Same band can be both the nearest zone and the deep zone.
    if pullback and deep and pullback["top"] == deep["top"] and pullback["bottom"] == deep["bottom"]:
        deep_plan = None

    if reachable(pullback) and pull_plan and pull_plan["rr"] >= 1.2:
        return pull_plan, grade
    if reachable(deep) and deep_plan and deep_plan["rr"] >= 1.2:
        return deep_plan, grade
    # Close to a zone that does not qualify: say so, don't fall through to a far plan.
    if reachable(pullback):
        return pull_plan, grade
    if reachable(deep):
        return deep_plan, grade
    for candidate in (pull_plan, deep_plan):
        if candidate and candidate["rr"] >= 1.2:
            return candidate, grade
    return pull_plan or deep_plan, grade


def _open_trade(raw_signals: list[dict], symbol: str, trade_side: str) -> dict | None:
    want = "bullish" if trade_side == "long" else "bearish"
    for sig in raw_signals or []:
        side = sig.get("side")
        if side == "long":
            side = "bullish"
        elif side == "short":
            side = "bearish"
        if sig.get("symbol") == symbol and side == want and sig.get("status") == "filled":
            return sig
    return None


def build_actions(book: dict, session: str, now: str, open_trades: list[dict] | None = None) -> list[dict]:
    """`book` maps symbol → open/adr/prev/candles. `now` is HH:MM. `open_trades` are raw signals."""
    now = _hhmm(now) or "15:29"
    frame = {}
    prefix = {}
    for sym, s in book.items():
        candles = [c for c in s.get("candles") or [] if c["t"] <= now]
        if not candles:
            continue
        prefix[sym] = candles
        op = s.get("open") if s.get("open") is not None else candles[0]["o"]
        frame[sym] = {
            "ltp": candles[-1]["c"],
            "open": op,
            "high": max(c["h"] for c in candles),
            "low": min(c["l"] for c in candles),
            "adr": s.get("adr"),
        }
    ranked, _, _ = rank_rows(frame, {})
    bull, bear = split_sides(ranked, 10)
    rows = []
    for trade_side, group, engine_side in (
        ("long", bull, "bullish"),
        ("short", bear, "bearish"),
    ):
        for row in group:
            sym = row["symbol"]
            candles = prefix.get(sym) or []
            s = book.get(sym) or {}
            det = analyze(candles, s.get("prev") or {}) if len(candles) >= 3 else {
                "candles": candles, "order_blocks": [], "fvgs": [], "liquidity": [], "structure": [],
            }
            ltp = row.get("ltp")
            adr = s.get("adr")
            buy, sell = base_zones(det, adr)
            deep = buy if trade_side == "long" else sell
            pull = _nearest_side(_active_side_zones(det, engine_side), ltp)
            plan, grade = choose_plan(det, trade_side, ltp, adr, pull, deep)
            trade = _open_trade(open_trades or [], sym, trade_side)
            if trade and trade.get("grade"):
                grade = trade.get("grade")
            state, reason, used = decide(
                now, trade_side, ltp, adr, pull, deep, plan,
                _broken(det, engine_side, ltp), trade,
            )
            entry = None if not used else used.get("entry")
            dist_pct, dist_adr = _distances(ltp, adr, entry)
            rows.append({
                "symbol": sym,
                "side": trade_side,
                "state": state,
                "reason": reason,
                "ltp": r2(ltp),
                "pullback_zone": _band(pull),
                "deep_zone": _band(deep),
                "plan": _public_plan(used),
                "distance_to_entry_pct": dist_pct,
                "distance_adr": dist_adr,
                "grade": grade,
                "updated_at": now,
            })
    return rows


def actions_feed(src, mode: str, session: str, t: str | None, book_prev: dict | None, data_root) -> dict:
    slot = load_pack(src, mode, session, t, book_prev, data_root)
    through = slot.get("through") or ""
    cached = _CACHE.get((mode, session, through))
    if cached is not None:
        out = dict(cached)
        out["mode"] = mode
        return out
    rows = build_actions(slot["book"], session, through or "15:29", slot.get("raw") or [])
    payload = {
        "session": session,
        "mode": mode,
        "replay_time": through if mode == "replay" else None,
        "updated_at": through,
        "symbols": rows,
    }
    _CACHE[(mode, session, through)] = payload
    if len(_CACHE) > 8:
        for old in list(_CACHE):
            if old[1] == session and old != (mode, session, through):
                _CACHE.pop(old, None)
    return payload
