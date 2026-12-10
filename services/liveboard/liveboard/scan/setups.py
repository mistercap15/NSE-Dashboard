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


def _discount(mid: float, eq: float) -> bool:
    return eq == eq and mid < eq


def _premium(mid: float, eq: float) -> bool:
    return eq == eq and mid > eq


def _levels(side: str, zone, atr: float, opposite: list, extreme: float):
    if side == "long":
        entry = zone.top
        stop = zone.bot - 0.05 * atr
        cands = [z.bot for z in opposite if z.bot > entry]
        if extreme == extreme and extreme > entry:
            cands.append(extreme)
        target = min(cands) if cands else None
    else:
        entry = zone.bot
        stop = zone.top + 0.05 * atr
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


def find_setups(symbol: str, rows: list[dict], swing_len: int = 15) -> list[dict]:
    if len(rows) < swing_len * 2 + 5:
        return []
    params = dict(P)
    params["swingLen"] = swing_len
    state = run(rows, params)
    close = rows[-1]["c"]
    atr = state["atr"][-1] or 0.0
    eq = state["eq"]
    out = []
    specs = (
        ("long", 1, state["bullOB"], state["bullF"], state["bearOB"], state["trTop"], False),
        ("short", -1, state["bearOB"], state["bearF"], state["bullOB"], state["trBot"], True),
    )
    for side, direction, obs, fvgs, opposite, extreme, counter in specs:
        breaks = [s for s in state["structs"] if s[2] == direction]
        swept = [s for s in state["sweeps"] if s[1] == direction]
        if not breaks or not swept:
            continue
        br = breaks[-1]
        if not any(s[0] < br[0] for s in swept):
            continue
        zones = [(z, "OB") for z in obs] + [(z, "FVG") for z in fvgs]
        for zone, kind in zones:
            mid = (zone.top + zone.bot) / 2
            if side == "long" and not _discount(mid, eq):
                continue
            if side == "short" and not _premium(mid, eq):
                continue
            in_zone = zone.bot <= close <= zone.top
            dist = (close - zone.top) if side == "long" else (zone.bot - close)
            near = atr > 0 and 0 <= dist <= 0.5 * atr
            if not in_zone and not near:
                continue
            levels = _levels(side, zone, atr, opposite, extreme)
            if not levels:
                continue
            entry, stop, target, risk, rr = levels
            status = "ready" if in_zone else "watch"
            label = "Ready" if in_zone else "Watch"
            born = rows[zone.t]["t"] if 0 <= zone.t < len(rows) else None
            why = [
                f"Sweep of {'lows' if side == 'long' else 'highs'} before {br[1]}",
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
                "in_zone": in_zone,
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
                "score": r2(rr + (2 if in_zone else 0) + (0 if counter else 1)),
                "pd_zone": state["zone"],
                "swing_trend": {1: "Bullish", -1: "Bearish", 0: "-"}[state["trend"]],
                "chart_url": f"https://www.tradingview.com/chart/?symbol=NSE:{symbol}",
                "qualified": True,
            })
    out.sort(key=lambda r: (0 if r["status"] == "ready" else 1, 1 if r["counter_edge"] else 0, -(r["score"] or 0)))
    return out
