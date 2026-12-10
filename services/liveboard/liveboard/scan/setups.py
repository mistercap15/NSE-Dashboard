"""Turn an SMC (Khilan) pass into trade setups.

Longs are the priority. A long needs a sweep of lows, then a bullish CHoCH or
BOS, then a pullback into a bullish order block or fair value gap that sits in
discount, with reward:risk of at least 1.2. Shorts use the mirror and are
flagged counter_edge because the backtests lost on them.
"""
from __future__ import annotations

from ..engine import r2
from .smc_port import P, run

MIN_RR = 1.2
# The sweep has to sit this many bars (at most) before the break it led to.
SWEEP_WINDOW = 60
# The stated rule needs a sweep before the break. Set False to also list
# structure-only setups (flagged sweep=False and scored lower).
REQUIRE_SWEEP = True
# A watch setup is structure in place with price still above (below, for a
# short) the zone, waiting for the pullback. The indicator's own max distance.
MAX_DIST_ATR = P["maxDistAtr"]
NEAR_ATR = 1.0
STOP_BUF_ATR = 0.25


def _discount(mid: float, eq: float) -> bool:
    return eq == eq and mid < eq


def _premium(mid: float, eq: float) -> bool:
    return eq == eq and mid > eq


def _levels(side: str, zone, atr: float, opposite: list, extreme: float):
    if side == "long":
        entry = zone.top
        stop = zone.bot - STOP_BUF_ATR * atr
        cands = [z.bot for z in opposite if z.bot > entry]
        if extreme == extreme and extreme > entry:
            cands.append(extreme)
        target = min(cands) if cands else None
    else:
        entry = zone.bot
        stop = zone.top + STOP_BUF_ATR * atr
        cands = [z.top for z in opposite if z.top < entry]
        if extreme == extreme and extreme < entry:
            cands.append(extreme)
        target = max(cands) if cands else None
    if target is None or entry == stop:
        return None
    risk = entry - stop if side == "long" else stop - entry
    reward = target - entry if side == "long" else entry - target
    if risk <= 0 or reward <= 0:
        return None
    rr = reward / risk
    if rr < MIN_RR:
        return None
    return entry, stop, target, risk, rr


def _tick(stats, side: str, stage: str, seen: set) -> None:
    """Count a symbol once per side and stage; used to see where a scan dies."""
    if stats is None or (side, stage) in seen:
        return
    seen.add((side, stage))
    key = f"{side}:{stage}"
    stats[key] = stats.get(key, 0) + 1


def find_setups(symbol: str, rows: list[dict], swing_len: int = 15, stats: dict | None = None) -> list[dict]:
    """stats, when given, is filled with how many symbols got through each stage."""
    if stats is not None:
        stats["symbols"] = stats.get("symbols", 0) + 1
    if len(rows) < swing_len * 2 + 5:
        return []
    if stats is not None:
        stats["enough_bars"] = stats.get("enough_bars", 0) + 1
    params = dict(P)
    params["swingLen"] = swing_len
    state = run(rows, params)
    close = rows[-1]["c"]
    atr = state["atr"][-1] or 0.0
    eq = state["eq"]
    if stats is not None and eq == eq:
        stats["swings"] = stats.get("swings", 0) + 1
    out = []
    seen: set = set()
    specs = (
        ("long", 1, state["bullOB"], state["bullF"], state["bearOB"], state["trTop"], False),
        ("short", -1, state["bearOB"], state["bearF"], state["bullOB"], state["trBot"], True),
    )
    for side, direction, obs, fvgs, opposite, extreme, counter in specs:
        if state["trend"] != direction:
            continue  # the last structure break must point this way
        _tick(stats, side, "trend", seen)
        breaks = [s for s in state["structs"] if s[2] == direction]
        swept = [s for s in state["sweeps"] if s[1] == direction]
        br = breaks[-1] if breaks else None
        if br is None:
            continue
        if swept:
            _tick(stats, side, "sweep", seen)
        sweep_ok = any(br[0] - SWEEP_WINDOW <= s[0] <= br[0] for s in swept)
        if REQUIRE_SWEEP and not sweep_ok:
            continue
        if sweep_ok:
            _tick(stats, side, "sweep_then_break", seen)
        zones = [(z, "OB") for z in obs] + [(z, "FVG") for z in fvgs]
        for zone, kind in zones:
            _tick(stats, side, "zone", seen)
            mid = (zone.top + zone.bot) / 2
            if side == "long" and not _discount(mid, eq):
                continue
            if side == "short" and not _premium(mid, eq):
                continue
            _tick(stats, side, "discount_premium", seen)
            last = rows[-1]
            if side == "long":
                in_zone = zone.bot <= close <= zone.top or (last["l"] <= zone.top and close >= zone.bot)
                dist = close - zone.top
            else:
                in_zone = zone.bot <= close <= zone.top or (last["h"] >= zone.bot and close <= zone.top)
                dist = zone.bot - close
            dist_atr = dist / atr if atr > 0 else None
            waiting = dist_atr is not None and 0 < dist_atr <= MAX_DIST_ATR
            if not in_zone and not waiting:
                continue
            _tick(stats, side, "in_zone_or_waiting", seen)
            levels = _levels(side, zone, atr, opposite, extreme)
            if not levels:
                continue
            entry, stop, target, risk, rr = levels
            _tick(stats, side, "rr_ok", seen)
            near = bool(in_zone or (dist_atr is not None and dist_atr <= NEAR_ATR))
            status = "ready" if in_zone else "watch"
            label = "Ready" if in_zone else "Watch"
            born = rows[zone.t]["t"] if 0 <= zone.t < len(rows) else None
            why = [
                (f"Sweep of {'lows' if side == 'long' else 'highs'} before {br[1]}" if sweep_ok
                 else f"No sweep of {'lows' if side == 'long' else 'highs'} before {br[1]}"),
                f"Bullish {br[1]}" if side == "long" else f"Bearish {br[1]}",
                f"{'Discount' if side == 'long' else 'Premium'} {kind} {r2(zone.bot)}-{r2(zone.top)}",
            ]
            if counter:
                why.append("Counter-edge short")
            out.append({
                "id": f"{symbol}:{kind}:{r2(zone.bot)}:{r2(zone.top)}:{born}",
                "symbol": symbol,
                "status": status,
                "status_label": label,
                "side": side,
                "counter_edge": counter,
                "zone_type": kind,
                "zone_low": r2(zone.bot),
                "zone_high": r2(zone.top),
                "zone_born": born,
                "entry_ref": r2(entry),
                "trigger": r2(entry),
                "sweep": sweep_ok,
                "in_zone": in_zone,
                "dist_atr": r2(dist_atr) if dist_atr is not None else None,
                "near": near,
                "stop": r2(stop),
                "risk_pct": r2(risk / entry * 100) if entry else None,
                "t1": r2(target),
                "t1_basis": "nearest opposing zone or range extreme",
                "t2": None,
                "t2_basis": None,
                "rr_t1": r2(rr),
                "rr_t2": None,
                "close": r2(close),
                "bar_high": r2(max(r["h"] for r in rows)),
                "bar_low": r2(min(r["l"] for r in rows)),
                "why": why,
                "score": r2(min(rr, 5.0) + (2 if in_zone else 1 if near else 0) + (0 if counter else 1) + (1 if sweep_ok else 0)),
                "pd_zone": state["zone"],
                "swing_trend": {1: "Bullish", -1: "Bearish", 0: "-"}[state["trend"]],
                "chart_url": f"https://www.tradingview.com/chart/?symbol=NSE:{symbol}",
                "qualified": True,
            })
    out.sort(key=lambda r: (0 if r["status"] == "ready" else 1, 1 if r["counter_edge"] else 0, -(r["score"] or 0)))
    return out
