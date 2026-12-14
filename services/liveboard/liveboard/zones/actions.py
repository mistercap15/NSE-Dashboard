"""One plain-English row per top-10 name, cached for the current minute.

Paper-test rule confirm-v1. An idea is the first pullback-zone setup of the
day for that stock and side. Price must trade into the zone and a 5-minute
candle must close back out; the fill is the next candle's open. No fill from
a candle labelled 11:30 or later.

WATCH        idea live, waiting for the dip and the close back out
CONFIRMING   price is in the zone, waiting for that close
ENTER        confirmed, entry is the next candle's open
IN_TRADE     filled and still open
AVOID        anything else, including a setup with no live idea behind it
"""

from __future__ import annotations

from ..engine import r2, rank_rows, split_sides
from .detect import analyze
from .quality import public_quality, zone_quality
from .service import base_zones
from .signals import SIGNAL_CONFIG, _hhmm, _targets, load_pack

APPROACH_ADR = 0.3
TOUCH_ADR = 0.05
NEW_ENTRY_FROM = "09:45"
NEW_ENTRY_UNTIL = "14:30"
# confirm-v1. Last fill is the open of the candle labelled 11:25.
ENTRY_DEADLINE = "11:30"
LAST_ENTRY_LABEL = "11:25"
RULE_VERSION = "confirm-v1"
MIN_RR = 1.2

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
        "target_kind": target.get("kind"),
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


def _zone_ref(z: dict, kind: str) -> dict:
    return {
        "kind": kind,
        "t": z["t"],
        "top": z["top"],
        "bottom": z["bottom"],
        "impulse": z.get("impulse"),
        "formed_t": z.get("formed_t") or z.get("break_t") or z["t"],
    }


def _active_side_zones(det: dict, side: str) -> list[dict]:
    out = []
    for z in det.get("order_blocks") or []:
        if z.get("side") == side and not z.get("mitigated") and not z.get("invalidated"):
            out.append(_zone_ref(z, "order_block"))
    for z in det.get("fvgs") or []:
        if z.get("side") == side and not z.get("filled"):
            out.append(_zone_ref(z, "fvg"))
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
            "quality": _idea_quality(None, pull, candles, det.get("avg_range"), ltp, candles[-1]["t"] if candles else now, now),
            "updated_at": now,
        })
    return rows


def _structure_bits(det: dict, engine_side: str) -> dict:
    structs = [e for e in det.get("structure") or [] if e.get("side") == engine_side]
    bos = structs[-1] if structs else None
    sweeps = []
    if bos:
        want = "sell" if engine_side == "bullish" else "buy"
        sweeps = [
            lv for lv in det.get("liquidity") or []
            if lv.get("swept") and lv.get("side") == want and (lv.get("swept_at") or "") <= bos["t"]
        ]
    sweep = max(sweeps, key=lambda lv: lv.get("swept_at") or "") if sweeps else None
    return {
        "structure_kind": None if not bos else bos.get("kind"),
        "structure_t": None if not bos else bos.get("t"),
        "sweep_kind": None if not sweep else sweep.get("kind"),
        "sweep_t": None if not sweep else sweep.get("swept_at"),
    }


def _mins(t: str) -> int:
    h, m = _hhmm(t).split(":")
    return int(h) * 60 + int(m)


def _gap_to_zone(price: float, zone: dict) -> float:
    if zone["bottom"] <= price <= zone["top"]:
        return 0.0
    return min(abs(price - zone["top"]), abs(price - zone["bottom"]))


def _near(price: float, zone: dict, adr: float | None) -> bool:
    reach = APPROACH_ADR * float(adr) if adr and adr > 0 else 0.0
    return _gap_to_zone(price, zone) <= reach


def _dipped(side: str, candle: dict, zone: dict) -> bool:
    if side == "bullish":
        return candle["l"] <= zone["top"]
    return candle["h"] >= zone["bottom"]


def _closed_out(side: str, candle: dict, zone: dict) -> bool:
    if side == "bullish":
        return candle["c"] > zone["top"]
    return candle["c"] < zone["bottom"]


def _zone_broke(side: str, candle: dict, zone: dict) -> bool:
    if side == "bullish":
        return candle["c"] < zone["bottom"]
    return candle["c"] > zone["top"]


def _r_multiple(sig: dict, price: float) -> float | None:
    entry, stop = sig.get("entry"), sig.get("stop")
    if entry is None or stop is None or price is None or entry == stop:
        return None
    risk = (entry - stop) if sig["side"] == "bullish" else (stop - entry)
    if risk <= 0:
        return None
    move = (price - entry) if sig["side"] == "bullish" else (entry - price)
    return move / risk


def _finish(sig: dict, status: str, reason: str | None, when: str, exit_price, r) -> None:
    from .signals import _expire
    if status == "expired":
        _expire(sig, when, reason or "Session closed")
    else:
        sig["status"] = status
        sig["status_time"] = when
        sig["reason"] = reason
    sig["exit_time"] = when
    sig["exit_price"] = exit_price
    sig["r"] = None if r is None else round(r, 4)
    sig["result"] = {"win": "W", "loss": "L"}.get(status, "expired")
    sig["phase"] = "done"


def _resolve_bar(sig: dict, candle: dict) -> None:
    """A bar that prints both stop and target is a loss, unless it closes beyond the target."""
    from .signals import _hit_stop, _hit_target, _plus
    if sig["status"] != "filled":
        return
    when = _plus(candle["t"], 5)
    side = sig["side"]
    hit_stop = _hit_stop(side, candle, sig["stop"])
    hit_target = _hit_target(side, candle, sig["target"])
    closed_through_target = (
        (side == "bullish" and candle["c"] >= sig["target"]) or
        (side == "bearish" and candle["c"] <= sig["target"])
    )
    if hit_stop and not (hit_target and closed_through_target):
        _finish(sig, "loss", None, when, sig["stop"], -1.0)
    elif hit_target:
        _finish(sig, "win", None, when, sig["target"], sig.get("rr"))


def _try_fill(sig: dict, entry_candle: dict, det: dict, prior: list, adr: float | None) -> None:
    """Fill at this candle's open. Reject the trade when reward:risk is under 1.2."""
    from .signals import _targets
    entry = entry_candle.get("o")
    if entry is None:
        return
    side = sig["side"]
    stop = sig["stop"]
    when = entry_candle["t"]
    if (side == "bullish" and entry <= stop) or (side == "bearish" and entry >= stop):
        _finish(sig, "missed", "Zone already ran", when, entry, 0.0)
        return
    target = _targets(det, prior, side, entry)
    risk = (entry - stop) if side == "bullish" else (stop - entry)
    reward = None if not target else ((target["price"] - entry) if side == "bullish" else (entry - target["price"]))
    rr = (reward / risk) if target and risk and reward and risk > 0 and reward > 0 else 0.0
    sig["entry"] = entry
    sig["entry_time"] = when
    if rr < MIN_RR:
        _finish(sig, "expired", "RR too low at entry", when, None, 0.0)
        return
    sig["target"] = target["price"]
    sig["target_kind"] = target.get("kind")
    sig["rr"] = rr
    sig["status"] = "filled"
    sig["status_time"] = when
    sig["fill_time"] = when
    sig["phase"] = "filled"
    sig["reason"] = None


def _idea_quality(sig, zone, candles, avg, price, asof_bar, clock):
    """Frozen tags from when the idea was born, otherwise the zone in front of us now."""
    if sig and sig.get("quality"):
        return sig["quality"]
    if not zone:
        return None
    return public_quality(zone_quality(zone, candles, avg, price, asof_bar, clock=clock))


def advance_idea(sig: dict, candle: dict, nxt: dict | None, det: dict, prior: list,
                 adr: float | None, nxt_closed: bool = False, entry_deadline: str | None = None) -> None:
    """Move one confirm-v1 idea forward on a fully closed 5-minute candle.

    `entry_deadline` defaults to 11:30. The edge report passes 12:00 for a
    shadow book. The live rule does not.
    """
    from .signals import _plus
    deadline = entry_deadline or ENTRY_DEADLINE
    last_label = _plus(deadline, -5)
    if sig.get("phase") == "done" or sig["status"] in ("win", "loss", "missed", "expired"):
        return
    label = candle["t"]
    close_at = _plus(label, 5)
    # The entry candle: fill at its open, then let a closed bar hit stop or target.
    if sig.get("entry_label") and label == sig["entry_label"] and sig["status"] != "filled":
        _try_fill(sig, candle, det, prior, adr)
        if sig["status"] == "filled":
            _resolve_bar(sig, candle)
        return
    if sig["status"] == "filled":
        _resolve_bar(sig, candle)
        return
    if label < sig.get("time") or label == sig.get("time"):
        return
    if not sig.get("entry_label") and label >= last_label:
        # Next open would be at or after the entry cutoff. That candle cannot fill.
        _finish(sig, "expired", "Past entry window", close_at, None, 0.0)
        return
    zone = sig["zone"]
    side = sig["side"]
    if _zone_broke(side, candle, zone):
        _finish(sig, "expired", "Zone broken", close_at, candle["c"], 0.0)
        return
    if _dipped(side, candle, zone):
        sig["touched"] = True
        sig["status"] = "confirming"
        sig["phase"] = "confirming"
        sig["away_since"] = None
    if sig.get("touched") and _closed_out(side, candle, zone):
        nxt_label = _plus(label, 5)
        if nxt_label >= deadline:
            _finish(sig, "expired", "Past entry window", close_at, None, 0.0)
            return
        sig["confirm_t"] = label
        sig["confirm_time"] = close_at
        sig["entry_label"] = nxt_label
        sig["phase"] = "ready"
        sig["status"] = "waiting_fill"
        sig["away_since"] = None
        if nxt and nxt.get("t") == nxt_label:
            _try_fill(sig, nxt, det, prior, adr)
            if nxt_closed and sig["status"] == "filled":
                _resolve_bar(sig, nxt)
        return
    # Still waiting. An hour outside the zone area cancels the idea.
    price = candle.get("c")
    if price is not None and not _near(price, zone, adr):
        since = sig.get("away_since")
        if not since:
            sig["away_since"] = close_at
        elif _mins(close_at) - _mins(sig["away_since"]) >= 60:
            _finish(sig, "expired", "Left the zone", close_at, price, 0.0)
    else:
        sig["away_since"] = None


def _display_plan(sig: dict, entry) -> dict | None:
    if entry is None or sig.get("stop") is None or sig.get("target") is None:
        return None
    return {
        "entry": entry, "stop": sig["stop"], "target": sig["target"],
        "rr": sig.get("rr"), "valid_until": LAST_ENTRY_LABEL,
    }


def _rows_at(book: dict, signals: list, stamp: str | None, cfg: dict, zcfg: dict) -> list:
    """Action board at `stamp`. Prices use the latest bar; a plan is shown only for a live idea."""
    if not stamp:
        return []
    frame = {}
    prefixes = {}
    for sym, s in book.items():
        bars = [c for c in (s.get("candles") or []) if c["t"] <= stamp]
        if not bars:
            continue
        prefixes[sym] = bars
        op = s.get("open") if s.get("open") is not None else bars[0]["o"]
        frame[sym] = {
            "ltp": bars[-1]["c"], "open": op,
            "high": max(c["h"] for c in bars), "low": min(c["l"] for c in bars),
            "adr": s.get("adr"),
        }
    ranked, _, _ = rank_rows(frame, {})
    bull, bear = split_sides(ranked, int(cfg.get("top_n") or 10))
    by_key = {(s["symbol"], s["side"]): s for s in signals}
    rows = []
    for trade_side, group, engine_side in (("long", bull, "bullish"), ("short", bear, "bearish")):
        for row in group:
            sym = row["symbol"]
            bars = prefixes.get(sym) or []
            s = book.get(sym) or {}
            adr = s.get("adr")
            ltp = row.get("ltp")
            det = analyze(bars, s.get("prev") or {}, zcfg) if len(bars) >= 3 else {
                "candles": bars, "order_blocks": [], "fvgs": [], "liquidity": [], "structure": [],
            }
            buy, sell = base_zones(det, adr)
            deep = buy if trade_side == "long" else sell
            pull = _nearest_side(_active_side_zones(det, engine_side), ltp)
            sig = by_key.get((sym, engine_side))
            grade = (sig or {}).get("grade") or _grade(det, engine_side)
            state, reason, used, zone_for_row = _action_state(sig, stamp, ltp, adr, pull, det, bars)
            if sig and sig.get("deep_zone"):
                deep_show = sig["deep_zone"]
            else:
                deep_show = deep
            entry = None if not used else used.get("entry")
            dist_pct, dist_adr = _distances(ltp, adr, entry)
            rows.append({
                "symbol": sym,
                "side": trade_side,
                "state": state,
                "reason": reason,
                "ltp": r2(ltp),
                "pullback_zone": _band(zone_for_row if zone_for_row else pull),
                "deep_zone": _band(deep_show),
                "plan": _public_plan(used),
                "distance_to_entry_pct": dist_pct,
                "distance_adr": dist_adr,
                "grade": grade,
                "quality": _idea_quality(sig, zone_for_row if zone_for_row else pull, bars, det.get("avg_range"), ltp, bars[-1]["t"] if bars else stamp, stamp),
                "updated_at": stamp,
            })
    return rows


def _action_state(sig, stamp, ltp, adr, pull, det, bars):
    """Return state, reason, plan, zone. WATCH and ENTER require a live idea."""
    if sig is None:
        if stamp < NEW_ENTRY_FROM:
            return "AVOID", "Zones still forming", None, pull
        if stamp >= ENTRY_DEADLINE:
            return "AVOID", "No new entries after 11:30", None, pull
        return "AVOID", _avoid_reason(ltp, adr, pull), None, pull
    if sig["status"] == "missed":
        return "AVOID", "Zone already ran", None, sig["zone"]
    if sig["status"] in ("win", "loss", "expired"):
        return "AVOID", "Already traded today", None, sig["zone"]
    if sig["status"] == "filled":
        r = _r_multiple(sig, ltp) if ltp is not None else None
        text = "In trade" if r is None else f"In trade: {r:+.1f}R"
        return "IN_TRADE", text, _display_plan(sig, sig.get("entry")), sig["zone"]
    if sig.get("phase") == "ready":
        entry = sig.get("entry") if sig.get("entry_time") else (ltp if ltp is not None else sig.get("entry"))
        # Prefer the next candle's open once that candle has started.
        return "ENTER", _enter_text(sig, entry), _display_plan(sig, entry), sig["zone"]
    if sig["status"] == "confirming" or sig.get("phase") == "confirming":
        return "CONFIRMING", "In the zone - wait for the close", _display_plan(sig, sig.get("entry")), sig["zone"]
    return "WATCH", "Wait for a 5-min candle to close back out of the zone", _display_plan(sig, sig.get("entry")), sig["zone"]


def _enter_text(sig, entry) -> str:
    if entry is None:
        return "Confirmed - entry is the next candle open"
    rr = sig.get("rr")
    rr_txt = "" if rr is None else f" ({rr:.1f}R)"
    return f"Entry {_px(entry)}, stop {_px(sig.get('stop'))}, target {_px(sig.get('target'))}{rr_txt}"


def _avoid_reason(ltp, adr, pull) -> str:
    if not pull:
        return "No active zone in the trade direction"
    if ltp is None or not adr:
        return "Waiting for a price and an ADR"
    gap = _gap_to_zone(ltp, pull)
    if adr and gap > APPROACH_ADR * adr:
        return f"Price is {gap / adr:.1f} ADR from the zones"
    return "Waiting for the candle to close"


def walk_session(book: dict, session: str, config: dict | None = None, through: str | None = None,
                 entry_deadline: str | None = None):
    """Confirm-v1 walk. Ideas change only on 5-minute candles that have closed by `through`.

    `entry_deadline` defaults to 11:30. Passing 12:00 builds the edge report's
    shadow book and does not change the live cutoff.
    """
    from .signals import SIGNAL_CONFIG, _expire, _new_signal, _plus, _zone_cfg

    cfg = dict(SIGNAL_CONFIG)
    if config:
        cfg.update(config)
    deadline = entry_deadline or ENTRY_DEADLINE
    zcfg = _zone_cfg(cfg)
    cap = _hhmm(through) if through else None
    times = sorted({c["t"] for s in book.values() for c in (s.get("candles") or [])})
    if cap:
        times = [t for t in times if t <= cap]
    # A candle labelled t is knowable at t+5. A replay at `cap` cannot see a later close.
    closed_times = [t for t in times if cap is None or _plus(t, 5) <= cap]
    ordered = {sym: list(s.get("candles") or []) for sym, s in book.items()}
    by_t = {sym: {c["t"]: c for c in ordered[sym]} for sym in book}
    prefix = {sym: [] for sym in book}
    cursor = {sym: 0 for sym in book}
    signals: list[dict] = []

    def idea_for(sym, side):
        for sig in signals:
            if sig["symbol"] == sym and sig["side"] == side:
                return sig
        return None

    def snapshot(upto: str):
        frame = {}
        closed_prefix = {}
        for sym, s in book.items():
            bars = [c for c in (s.get("candles") or []) if c["t"] <= upto and (cap is None or _plus(c["t"], 5) <= (cap or upto))]
            # `upto` is a closed label, so every bar up to it is closed.
            bars = [c for c in (s.get("candles") or []) if c["t"] <= upto]
            if not bars:
                continue
            closed_prefix[sym] = bars
            op = s.get("open") if s.get("open") is not None else bars[0]["o"]
            frame[sym] = {
                "ltp": bars[-1]["c"], "open": op,
                "high": max(c["h"] for c in bars), "low": min(c["l"] for c in bars),
                "adr": s.get("adr"),
            }
        return frame, closed_prefix

    for t in closed_times:
        shown = _plus(t, 5)
        for sym, candles in ordered.items():
            i = cursor[sym]
            while i < len(candles) and candles[i]["t"] <= t:
                prefix[sym].append(candles[i])
                i += 1
            cursor[sym] = i
        # Manage ideas that already exist, including names that left the top 10.
        for sig in list(signals):
            if sig.get("phase") == "done" or sig["status"] in ("win", "loss", "missed", "expired"):
                continue
            candle = by_t.get(sig["symbol"], {}).get(t)
            if candle is None or t == sig.get("time"):
                # No print, or this is the candle that created the idea.
                if candle is not None and t == sig.get("time"):
                    continue
                if candle is None and sig.get("entry_label") == t:
                    continue
                continue
            sym = sig["symbol"]
            prior = [c for c in prefix[sym] if c["t"] < (sig.get("entry_label") or "99:99")]
            det = analyze(prior or prefix[sym], (book.get(sym) or {}).get("prev") or {}, zcfg) if len(prior or prefix[sym]) >= 3 else {
                "candles": prior, "order_blocks": [], "fvgs": [], "liquidity": [], "structure": [],
            }
            nxt_label = sig.get("entry_label")
            nxt = by_t.get(sym, {}).get(nxt_label) if nxt_label else by_t.get(sym, {}).get(_plus(t, 5))
            nxt_closed = bool(nxt) and (cap is None or _plus(nxt["t"], 5) <= cap)
            if nxt and cap and nxt["t"] > cap:
                nxt = None
            advance_idea(sig, candle, nxt, det, prior, (book.get(sym) or {}).get("adr"), nxt_closed, entry_deadline=deadline)
        if shown >= "15:15":
            for sig in signals:
                if sig["status"] == "filled":
                    last = prefix.get(sig["symbol"]) or []
                    px = last[-1]["c"] if last else sig.get("entry")
                    _finish(sig, "expired", "Session closed", "15:15", px, _r_multiple(sig, px) if px is not None else 0.0)
                elif sig["status"] in ("waiting_fill", "confirming"):
                    _expire(sig, "15:15", "Past entry window" if shown >= deadline else "Session closed")
                    sig["result"] = "expired"
                    sig["r"] = 0.0
                    sig["phase"] = "done"
        frame, closed_prefix = snapshot(t)
        ranked, _, _ = rank_rows(frame, {})
        bull, bear = split_sides(ranked, int(cfg["top_n"]))
        if shown < NEW_ENTRY_FROM or shown >= deadline:
            continue
        for trade_side, group, engine_side in (("long", bull, "bullish"), ("short", bear, "bearish")):
            for rank, row in enumerate(group, 1):
                sym = row["symbol"]
                if idea_for(sym, engine_side):
                    continue
                bars = closed_prefix.get(sym) or []
                if not bars or bars[-1]["t"] != t:
                    continue
                s = book.get(sym) or {}
                adr = s.get("adr")
                det = analyze(bars, s.get("prev") or {}, zcfg) if len(bars) >= 3 else {
                    "candles": bars, "order_blocks": [], "fvgs": [], "liquidity": [], "structure": [],
                }
                ltp = row.get("ltp")
                buy, sell = base_zones(det, adr)
                deep = buy if trade_side == "long" else sell
                pull = _nearest_side(_active_side_zones(det, engine_side), ltp)
                if not pull or ltp is None or not _near(ltp, pull, adr):
                    continue
                if (engine_side == "bullish" and ltp <= pull["bottom"]) or (engine_side == "bearish" and ltp >= pull["top"]):
                    continue
                plan = _plan_for(det, engine_side, pull, adr)
                if not plan or plan["rr"] < MIN_RR:
                    continue
                grade = _grade(det, engine_side) or "B"
                quality = public_quality(zone_quality(
                    pull, bars, det.get("avg_range"), ltp, t, clock=shown,
                ))
                born = {
                    "side": engine_side, "grade": grade,
                    "zone_kind": pull.get("kind") or "zone", "zone_t": pull.get("t") or t,
                    "zone_top": pull["top"], "zone_bottom": pull["bottom"],
                    "quality": quality,
                    "entry": plan["entry"], "stop": plan["stop"], "target": plan["target"],
                    "target_kind": plan.get("target_kind"), "rr": plan["rr"],
                    "approach": (APPROACH_ADR * float(adr)) if adr else 0.0,
                    "deep_zone": None if not deep else {"top": deep["top"], "bottom": deep["bottom"]},
                    "clock_started": shown, "expire_at": None,
                }
                born.update(_structure_bits(det, engine_side))
                sig = _new_signal(session, sym, rank, t, born, cfg)
                sig.update({
                    "phase": "watch", "touched": False, "confirm_time": None, "confirm_t": None,
                    "entry_label": None, "entry_time": None, "exit_time": None, "exit_price": None,
                    "r": None, "result": None, "away_since": None, "adr": adr,
                })
                signals.append(sig)
    # Anything still waiting after the entry window, or still open at the close.
    stamp = cap or (times[-1] if times else None)
    if stamp and stamp >= deadline:
        for sig in signals:
            if sig["status"] in ("waiting_fill", "confirming") and not sig.get("fill_time"):
                _expire(sig, deadline, "Past entry window")
                sig["result"] = "expired"
                sig["r"] = 0.0
                sig["phase"] = "done"
    if stamp and stamp >= "15:15":
        for sig in signals:
            if sig["status"] == "filled":
                last = [c for c in (book.get(sig["symbol"]) or {}).get("candles") or [] if c["t"] <= stamp]
                px = last[-1]["c"] if last else sig.get("entry")
                _finish(sig, "expired", "Session closed", "15:15", px, _r_multiple(sig, px) if px is not None else 0.0)
    # Drop anything that would only be knowable after the requested minute.
    if cap:
        signals[:] = [s for s in signals if (s.get("shown_at") or "") <= cap]
    rows = _rows_at(book, signals, stamp, cfg, zcfg)
    return signals, rows


def actions_feed(src, mode: str, session: str, t: str | None, book_prev: dict | None, data_root) -> dict:
    slot = load_pack(src, mode, session, t, book_prev, data_root)
    through = slot.get("through") or ""
    return {
        "session": session,
        "mode": mode,
        "replay_time": through if mode == "replay" else None,
        "updated_at": through,
        "rule_version": RULE_VERSION,
        "paper_test": True,
        "symbols": slot.get("actions") or [],
    }
