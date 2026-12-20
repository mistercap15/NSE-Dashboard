#!/usr/bin/env python3
"""T2-B1 bar-by-bar simulator (GOLDM / SILVERM prior-day breakout, intraday only).

Mirrors /workspace/quantlab/mcx_intraday/engine.py (B1 entry, roll, costs) and the 1-lot exit
'be1.5_full2.5R' in /workspace/quantlab/reverse_combo_search/audit_track4b.py:
  - trend T2 from prior completed day: long if EMA20>EMA50 & close>EMA20; short mirror; else no trade
  - first 15m close beyond prior-day high (long) / low (short); enter next bar open
    (engine.run: if that first breakout cannot be traded because the entry would gap past the stop or
     risk > 1.0*ATR, later breakout closes may still qualify; a breakout whose entry bar is after the
     21:00 bar ends the day)
  - stop = level -/+ 0.35*ATR(14, daily)
  - stop checked first each bar (gap-through at open filled at open, except on the entry bar)
  - full TP at entry + 2.5R; otherwise move stop to breakeven once price reaches entry + 1.5R
  - time exit at close of the second-to-last bar of the session
  - costs: Rs20/order brokerage, exchange 0.0021%, SEBI 0.0001%, GST 18%, stamp 0.002% buy,
    CTT 0.01% sell; slippage 1 tick per side.
The simulation is a pure function of (plan, bars) so re-running it on the same bars is idempotent.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd

from feed import SPEC

SLIP_TICKS = 1
EXIT_VARIANT = "be1.5_full2.5R"


def costs(price, qty_lots, mult, side_buy, n_orders):
    tv = price * mult * qty_lots
    brok = 20.0 * n_orders
    exch = tv * 0.000021
    sebi = tv * 1e-6
    gst = 0.18 * (brok + exch + sebi)
    stamp = tv * 0.00002 if side_buy else 0.0
    ctt = 0.0 if side_buy else tv * 0.0001
    return brok + exch + sebi + gst + stamp + ctt


def _hm(ts) -> int:
    return ts.hour * 60 + ts.minute


def simulate_day(plan: dict, bars: pd.DataFrame, session_over: bool, slip_ticks: int = SLIP_TICKS,
                 exit_variant: str = EXIT_VARIANT, eod_bar=None) -> dict:
    """eod_bar: optional Timestamp of the scheduled time-exit bar (second-to-last bar). When that bar is
    complete, the time exit is applied even if the session's final bar has not printed yet."""
    """bars: completed 15m bars of the session (DatetimeIndex, IST), in order.
    session_over: True if the session's final bar is known to be complete."""
    sym = plan["symbol"]
    sp = SPEC[sym]
    mult, tick = sp["mult"], sp["tick"]
    slip = slip_ticks * tick
    res = dict(symbol=sym, session=plan["session"], state="NO_TRADE", events=[], trade=None,
               position=None, bias=plan.get("bias", 0))
    if not plan.get("ok") or plan.get("bias", 0) == 0:
        res["reason"] = plan.get("reason") or "trend filter flat"
        return res
    tdir = int(plan["bias"])
    lev, stop = float(plan["trigger"]), float(plan["stop"])
    atr = float(plan["atr"])
    n = len(bars)
    res["state"] = "WAITING"
    if n == 0:
        return res
    t = bars.index
    o, h, l, c = (bars[x].values for x in ("open", "high", "low", "close"))
    lastentry_time = 21 * 60

    # ---- entry scan (engine.run B1 semantics)
    sig = None
    k = 0
    while k < n and sig is None:
        broke = (c[k] > lev) if tdir == 1 else (c[k] < lev)
        if broke:
            j = k + 1
            if _hm(t[k]) >= lastentry_time:  # entry bar j would start after 21:00 -> j > lastentry
                res["state"] = "NO_ENTRY_TOO_LATE"
                res["events"].append(dict(type="SKIP", bar=t[k].isoformat(),
                    text=f"{sym} breakout 15m close {c[k]:.0f} at {t[k].strftime('%H:%M')} but entry bar would be after 21:00 - no trade today"))
                return res
            if j >= n:
                # next bar not completed yet; if it is the EOD exit bar or later it cannot be entered
                res["state"] = "SIGNAL_PENDING_ENTRY"
                res["signal_bar"] = t[k].isoformat()
                if session_over:
                    res["state"] = "NO_ENTRY_TOO_LATE"
                return res
            xb = (n - 2) if session_over else None
            if eod_bar is not None:
                prior = [i for i in range(n) if t[i] < eod_bar]
                if any(t[i] >= eod_bar for i in range(n)) and prior:
                    xb = prior[-1] if xb is None else min(xb, prior[-1])
            if xb is not None and j >= xb:
                res["state"] = "NO_ENTRY_TOO_LATE"
                return res
            if eod_bar is not None and t[j] >= eod_bar:
                res["state"] = "NO_ENTRY_TOO_LATE"
                return res
            ent = float(o[j])
            risk = (ent - stop) * tdir
            if 0 < risk <= 1.0 * atr:
                sig = (k, j, ent, risk)
                break
            res["events"].append(dict(type="SKIP_SIGNAL", bar=t[k].isoformat(),
                text=f"{sym} breakout close {c[k]:.0f} ({t[k].strftime('%H:%M')}) skipped: next open {ent:.0f}, risk {risk:.0f} outside (0, ATR {atr:.0f}]"))
        k += 1
    if sig is None:
        return res
    k, j, ent, risk = sig
    side = "LONG" if tdir == 1 else "SHORT"
    T1 = ent + tdir * 1.5 * risk
    if exit_variant == "be1.5_full2.5R":
        T2 = ent + tdir * 2.5 * risk
    elif exit_variant.startswith("full_"):
        T2 = ent + tdir * float(exit_variant.split("_")[1].replace("R", ""))
    else:
        raise ValueError(exit_variant)
    res["events"].append(dict(type="ENTRY", bar=t[j].isoformat(),
        text=(f"ENTRY {sym} {side} 1 lot @ {ent:.0f} ({t[j].strftime('%H:%M')} bar open; signal 15m close {c[k]:.0f} "
              f"at {(t[k] + pd.Timedelta(minutes=15)).strftime('%H:%M')} vs level {lev:.0f}) | SL {stop:.0f} | "
              f"BE trigger {T1:.0f} | TP {T2:.0f}")))
    st = stop
    be_armed = False
    exit_fill = None
    xbar = n - 2 if session_over else None
    if eod_bar is not None:
        idx = [i for i in range(n) if t[i] == eod_bar]
        if idx:
            xbar = idx[0] if xbar is None else min(xbar, idx[0])
        elif session_over:
            pass
        elif n and t[-1] > eod_bar:
            xbar = max(i for i in range(n) if t[i] < eod_bar) if any(t[i] < eod_bar for i in range(n)) else None
    last_checked = j - 1
    for m in range(j, n):
        if xbar is not None and m > xbar:
            break
        last_checked = m
        is_xbar = xbar is not None and m == xbar
        # stop first (conservative)
        if tdir == 1:
            if o[m] <= st and m > j:
                exit_fill = (float(o[m]), "BE" if be_armed else "SL", m); break
            if l[m] <= st:
                exit_fill = (float(st), "BE" if be_armed else "SL", m); break
        else:
            if o[m] >= st and m > j:
                exit_fill = (float(o[m]), "BE" if be_armed else "SL", m); break
            if h[m] >= st:
                exit_fill = (float(st), "BE" if be_armed else "SL", m); break
        if exit_variant == "be1.5_full2.5R":
            if (h[m] >= T2) if tdir == 1 else (l[m] <= T2):
                exit_fill = (float(T2), "TP", m); break
            if not be_armed and ((h[m] >= T1) if tdir == 1 else (l[m] <= T1)):
                be_armed = True
                st = ent
                res["events"].append(dict(type="SL_TO_BE", bar=t[m].isoformat(),
                    text=f"SL->BE {sym} {side}: 1.5R {T1:.0f} touched in {t[m].strftime('%H:%M')} bar, stop moved to entry {ent:.0f}"))
        else:
            if (h[m] >= T2) if tdir == 1 else (l[m] <= T2):
                exit_fill = (float(T2), "TP", m); break
        if is_xbar:
            exit_fill = (float(c[m]), "EOD", m); break

    pos = dict(side=side, dir=tdir, entry=ent, entry_bar=t[j].isoformat(), signal_bar=t[k].isoformat(),
               init_stop=stop, stop=st, be_armed=be_armed, risk=risk, be_trigger=T1, target=T2,
               level=lev, last_bar=t[last_checked].isoformat() if last_checked >= 0 else None)
    if exit_fill is None:
        res["state"] = "OPEN"
        res["position"] = pos
        mtm_px = float(c[last_checked]) if last_checked >= j else ent
        pos["last_price"] = mtm_px
        pos["mtm_points"] = (mtm_px - ent) * tdir
        return res

    px, why, m = exit_fill
    ent_f = ent + tdir * slip
    px_f = px - tdir * slip
    gross = (px_f - ent_f) * tdir * mult
    cost = costs(ent_f, 1.0, mult, tdir == 1, 1) + costs(px_f, 1.0, mult, tdir == -1, 1)
    net = gross - cost
    exit_time = t[m] + pd.Timedelta(minutes=15) if why == "EOD" else t[m]
    trade = dict(symbol=sym, session=plan["session"], contract=plan.get("contract_expiry"), side=side,
                 signal_bar=t[k].isoformat(), entry_bar=t[j].isoformat(), entry=ent, entry_fill=round(ent_f, 2),
                 init_stop=round(stop, 2), be_armed=be_armed, risk_pts=round(risk, 2), target=round(T2, 2),
                 exit_bar=t[m].isoformat(), exit_time=exit_time.isoformat(), exit=round(px, 2),
                 exit_fill=round(px_f, 2), exit_reason=why, gross=round(gross, 2), cost=round(cost, 2),
                 net=round(net, 2), R=round(net / (risk * mult), 3))
    label = {"SL": "STOP", "BE": "BREAKEVEN STOP", "TP": "TARGET", "EOD": "EOD SQUARE-OFF"}[why]
    res["events"].append(dict(type="EXIT_" + why, bar=t[m].isoformat(),
        text=(f"EXIT {sym} {side} {label} @ {px:.0f} ({t[m].strftime('%H:%M')} bar) | entry {ent:.0f} | "
              f"gross Rs {gross:,.0f} | costs+slip Rs {(gross - net):,.0f} | net Rs {net:,.0f}")))
    res["state"] = "CLOSED"
    res["trade"] = trade
    return res
