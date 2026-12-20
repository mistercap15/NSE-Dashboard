#!/usr/bin/env python3
"""Timer worker: refresh T2-B1 plans, paper-simulate, and (when LIVE) drive Upstox.

Default mode is PAPER. LIVE placement is gated by kv mode, armed, MCX_LIVE_ENABLED,
and an active trading token. The verified feed.py + strategy.py path is the source
of truth for indicators, breakout, stop, BE, TP, EOD and costs.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import feed  # noqa: E402
from db import (  # noqa: E402
    audit, default_kv, init_db, iso_now, kv_get, kv_set, list_trades, session,
    trade_summary, upsert_plan, upsert_trade, insert_order, connect,
)
from feed import IST, SPEC, now_ist  # noqa: E402
from guards import GuardError, live_enabled  # noqa: E402
from runner import SYMBOLS, Engine, parse_asof, session_complete  # noqa: E402
from strategy import simulate_day  # noqa: E402
from tokens import load_token  # noqa: E402
from upstox_broker import BrokerError, UpstoxBroker  # noqa: E402

LEDGER = Path(os.environ.get("MCX_DATA_DIR") or (HERE / "data")) / "ledger"


def _bias_label(plan: dict) -> str:
    if not plan.get("ok"):
        return "No-Trade"
    return plan.get("bias_label") or {1: "Long", -1: "Short", 0: "No-Trade"}.get(int(plan.get("bias") or 0), "No-Trade")


def _idea_status(sim: dict, plan: dict) -> str:
    st = (sim or {}).get("state") or "WAITING"
    mapping = {
        "WAITING": "watching",
        "SIGNAL_PENDING_ENTRY": "triggered",
        "OPEN": "open",
        "CLOSED": "closed",
        "NO_TRADE": "no_trade",
        "NO_ENTRY_TOO_LATE": "too_late",
        "NO_DATA": "no_data",
        "NOT_STARTED": "not_started",
    }
    if not plan.get("ok"):
        return "unavailable"
    return mapping.get(st, st.lower())


def _levels_from_plan(plan: dict, sim: dict) -> dict:
    """Pre-trade BE/target use the trigger as a provisional entry so ideas are visible."""
    trigger = plan.get("trigger")
    stop = plan.get("stop")
    atr = plan.get("atr")
    bias = int(plan.get("bias") or 0)
    be = target = None
    pos = (sim or {}).get("position")
    trade = (sim or {}).get("trade")
    if pos:
        be = pos.get("be_trigger")
        target = pos.get("target")
        stop = pos.get("stop")
    elif trade:
        be = None
        target = trade.get("target")
        stop = trade.get("init_stop")
    elif trigger is not None and stop is not None and bias != 0:
        risk = (float(trigger) - float(stop)) * bias
        if risk > 0:
            be = float(trigger) + bias * 1.5 * risk
            target = float(trigger) + bias * 2.5 * risk
    return dict(trigger_price=trigger, stop_price=stop, be_price=be, target_price=target, atr14=atr)


def _ltp_from_bars(bars: pd.DataFrame) -> float | None:
    if bars is None or not len(bars):
        return None
    return float(bars.close.iloc[-1])


def _open_position(sim: dict) -> dict | None:
    pos = (sim or {}).get("position")
    if not pos:
        return None
    return dict(
        side=pos.get("side"),
        entry=pos.get("entry"),
        stop=pos.get("stop"),
        be_armed=pos.get("be_armed"),
        target=pos.get("target"),
        last_price=pos.get("last_price"),
        mtm_points=pos.get("mtm_points"),
    )


def _trade_row(sim_trade: dict, mode: str) -> dict:
    t = sim_trade
    return dict(
        session_date=t["session"],
        symbol=t["symbol"],
        contract=t.get("contract"),
        mode=mode,
        side=t.get("side"),
        lots=1,
        entry_price=t.get("entry_fill", t.get("entry")),
        exit_price=t.get("exit_fill", t.get("exit")),
        stop_price=t.get("init_stop"),
        target_price=t.get("target"),
        exit_reason=t.get("exit_reason"),
        gross_pnl=t.get("gross"),
        costs=t.get("cost"),
        net_pnl=t.get("net"),
        entered_at=t.get("entry_bar"),
        exited_at=t.get("exit_time") or t.get("exit_bar"),
        trade_json=t,
    )


def session_date_for(engine: Engine) -> dt.date:
    return engine.upcoming_session()


def persist_ideas(conn, engine: Engine, results: dict, session_d: dt.date, mode: str) -> None:
    for sym in SYMBOLS:
        plan = feed.plan_for(engine.data[sym], session_d)
        key = (sym, session_d)
        r = results.get(key)
        sim = (r or {}).get("sim") or {}
        bars = (r or {}).get("bars")
        if bars is None:
            contract = plan.get("contract_expiry")
            bars = engine.day_bars(sym, session_d, contract)
        levels = _levels_from_plan(plan, sim)
        upsert_plan(conn, dict(
            session_date=session_d.isoformat(),
            symbol=sym,
            contract=plan.get("contract_expiry"),
            instrument_key=plan.get("instrument_key"),
            bias=_bias_label(plan),
            status=_idea_status(sim, plan),
            ltp=_ltp_from_bars(bars) if bars is not None else None,
            open_position=_open_position(sim),
            plan_json=plan,
            **levels,
        ))
        if mode == "PAPER" and sim.get("trade"):
            upsert_trade(conn, _trade_row(sim["trade"], "PAPER"))


def _count_live_trades(conn, session_date: str, symbol: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM trades WHERE session_date=? AND symbol=? AND mode='LIVE'",
        (session_date, symbol),
    ).fetchone()
    return int(row["n"] if row else 0)


def _live_state(conn, symbol: str, session_date: str) -> dict:
    raw = kv_get(conn, f"live:{session_date}:{symbol}")
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {}


def _set_live_state(conn, symbol: str, session_date: str, state: dict) -> None:
    kv_set(conn, f"live:{session_date}:{symbol}", state)


def manage_live(conn, engine: Engine, results: dict, session_d: dt.date, broker: UpstoxBroker,
                armed: bool) -> list[str]:
    notes = []
    asof = engine.asof
    now_ts = asof.timestamp()
    for sym in SYMBOLS:
        r = results.get((sym, session_d))
        if not r:
            continue
        plan, sim, bars = r["plan"], r["sim"], r["bars"]
        state = _live_state(conn, sym, session_d.isoformat())
        last_end = None
        if bars is not None and len(bars):
            last_end = (bars.index[-1] + pd.Timedelta(minutes=15)).timestamp()
        ltp = None
        ikey = plan.get("instrument_key")
        if ikey:
            try:
                ltp = broker.ltp(ikey)
            except Exception:
                ltp = _ltp_from_bars(bars)
        else:
            ltp = _ltp_from_bars(bars)

        # Reconcile exchange fills: if SL or TP filled, cancel the opposite leg.
        if state.get("open"):
            try:
                rec = broker.reconcile()
            except Exception as e:
                notes.append(f"{sym} reconcile failed: {e}")
                rec = {}
            book = rec.get("orderbook") or []
            filled = {o.get("order_id"): o for o in book if str(o.get("status") or "").lower() in
                      ("complete", "filled", "complete ")}
            sl_id, tp_id = state.get("sl_order_id"), state.get("tp_order_id")
            sl_fill = filled.get(sl_id) if sl_id else None
            tp_fill = filled.get(tp_id) if tp_id else None
            if sl_fill or tp_fill:
                winner = sl_fill or tp_fill
                other = tp_id if sl_fill else sl_id
                if other:
                    try:
                        broker.cancel_order(other)
                    except BrokerError:
                        pass
                px = float(winner.get("average_price") or winner.get("price") or ltp or 0)
                why = "SL" if sl_fill and not state.get("be_armed") else ("BE" if sl_fill else "TP")
                _close_live_trade(conn, plan, state, px, why, asof)
                state["open"] = False
                _set_live_state(conn, sym, session_d.isoformat(), state)
                notes.append(f"{sym} live exit {why} @ {px}")
                continue

            # Move SL-M to breakeven once 1.5R prints (strategy be_armed).
            pos = sim.get("position") or {}
            if pos.get("be_armed") and not state.get("be_armed") and state.get("sl_order_id"):
                try:
                    broker.move_stop_to_be(state["sl_order_id"], float(state["entry"]), lots=1)
                    state["be_armed"] = True
                    state["stop"] = float(state["entry"])
                    _set_live_state(conn, sym, session_d.isoformat(), state)
                    insert_order(conn, dict(
                        session_date=session_d.isoformat(), symbol=sym, mode="LIVE",
                        role="BE_MODIFY", broker_order_id=state["sl_order_id"],
                        side=state.get("side"), lots=1, order_type="SL-M",
                        trigger_price=state["entry"], status="modified",
                    ))
                    notes.append(f"{sym} SL-M moved to breakeven {state['entry']}")
                except (BrokerError, GuardError) as e:
                    notes.append(f"{sym} BE modify failed: {e}")

            # EOD flatten before MCX close (strategy time-exit / session over).
            if r.get("session_over") or sim.get("state") == "CLOSED" and (sim.get("trade") or {}).get("exit_reason") == "EOD":
                try:
                    if state.get("sl_order_id"):
                        broker.cancel_order(state["sl_order_id"])
                    if state.get("tp_order_id"):
                        broker.cancel_order(state["tp_order_id"])
                    broker.flatten_market(
                        instrument_token=ikey, side=state.get("side") or "LONG", lots=1,
                    )
                    px = ltp or _ltp_from_bars(bars) or state.get("entry")
                    _close_live_trade(conn, plan, state, float(px), "EOD", asof)
                    state["open"] = False
                    _set_live_state(conn, sym, session_d.isoformat(), state)
                    notes.append(f"{sym} EOD flatten")
                except (BrokerError, GuardError) as e:
                    notes.append(f"{sym} EOD flatten failed: {e}")
            continue

        # New entries only when armed and the verified simulator says we should be in / just entered.
        if not armed:
            continue
        if sim.get("state") not in ("OPEN", "SIGNAL_PENDING_ENTRY") and not (
            sim.get("state") == "CLOSED" and sim.get("trade")
        ):
            # SIGNAL_PENDING_ENTRY: breakout close printed, next bar open is the entry.
            if sim.get("state") != "SIGNAL_PENDING_ENTRY":
                continue
        if sim.get("state") == "SIGNAL_PENDING_ENTRY":
            # Wait until the entry bar has opened; worker runs a few seconds after 15m close,
            # which is the start of the entry bar — place now at market, matching next-bar open.
            pass
        elif sim.get("state") == "OPEN" and not state.get("entered"):
            pass
        elif sim.get("trade") and not state.get("entered"):
            # Paper sim already completed the day; still allow a live entry only if we never entered
            # and the session is not over. If the sim already closed, skip chasing.
            if r.get("session_over"):
                continue
        else:
            if state.get("entered"):
                continue
            if sim.get("state") not in ("OPEN", "SIGNAL_PENDING_ENTRY"):
                continue

        if state.get("entered"):
            continue
        if not plan.get("ok") or int(plan.get("bias") or 0) == 0:
            continue
        if _count_live_trades(conn, session_d.isoformat(), sym) >= 1:
            continue
        if not ikey:
            notes.append(f"{sym} missing instrument_key")
            continue

        side = "LONG" if int(plan["bias"]) == 1 else "SHORT"
        ref = float(plan["trigger"])
        stop = float(plan["stop"])
        # Provisional risk from trigger; live fill will reset BE/TP from actual entry via sim.
        risk = (ref - stop) * int(plan["bias"])
        target = ref + int(plan["bias"]) * 2.5 * max(risk, 0)
        try:
            placed = broker.enter_bracket(
                symbol=sym, instrument_token=ikey, side=side, lots=1,
                stop=stop, target=target, ref_price=ref, ltp=float(ltp or ref),
                last_bar_end_ts=last_end or 0, now_ts=now_ts,
                trades_today=_count_live_trades(conn, session_d.isoformat(), sym),
            )
        except (GuardError, BrokerError) as e:
            notes.append(f"{sym} live entry blocked: {e}")
            audit(conn, "live_entry_blocked", dict(symbol=sym, error=str(e)))
            continue

        def _oid(resp):
            data = (resp or {}).get("data") or {}
            ids = data.get("order_ids") or []
            return ids[0] if ids else data.get("order_id")

        entry_id, sl_id, tp_id = _oid(placed["entry"]), _oid(placed["stop"]), _oid(placed["target"])
        fill_px = float(ltp or ref)
        state = dict(
            entered=True, open=True, side=side, entry=fill_px, stop=stop, target=target,
            entry_order_id=entry_id, sl_order_id=sl_id, tp_order_id=tp_id, be_armed=False,
            instrument_key=ikey, contract=plan.get("contract_expiry"),
        )
        _set_live_state(conn, sym, session_d.isoformat(), state)
        for role, resp, otype, px, trig in (
            ("ENTRY", placed["entry"], "MARKET", 0, 0),
            ("SL", placed["stop"], "SL-M", 0, stop),
            ("TP", placed["target"], "LIMIT", target, 0),
        ):
            insert_order(conn, dict(
                session_date=session_d.isoformat(), symbol=sym, mode="LIVE", role=role,
                broker_order_id=_oid(resp), side=side, lots=1, order_type=otype,
                price=px, trigger_price=trig, status="placed", payload=resp,
            ))
        notes.append(f"{sym} LIVE entry {side} SL {stop} TP {target}")
        audit(conn, "live_entry", dict(symbol=sym, side=side, stop=stop, target=target))
    return notes


def _close_live_trade(conn, plan, state, exit_px, reason, asof) -> None:
    from strategy import costs, SLIP_TICKS
    sym = plan["symbol"]
    spec = SPEC[sym]
    tdir = 1 if state.get("side") == "LONG" else -1
    slip = SLIP_TICKS * spec["tick"]
    ent = float(state["entry"])
    ent_f = ent + tdir * slip
    px_f = float(exit_px) - tdir * slip
    gross = (px_f - ent_f) * tdir * spec["mult"]
    cost = costs(ent_f, 1.0, spec["mult"], tdir == 1, 1) + costs(px_f, 1.0, spec["mult"], tdir == -1, 1)
    net = gross - cost
    upsert_trade(conn, dict(
        session_date=plan["session"], symbol=sym, contract=plan.get("contract_expiry"),
        mode="LIVE", side=state.get("side"), lots=1, entry_price=round(ent_f, 2),
        exit_price=round(px_f, 2), stop_price=state.get("stop"), target_price=state.get("target"),
        exit_reason=reason, gross_pnl=round(gross, 2), costs=round(cost, 2), net_pnl=round(net, 2),
        entered_at=state.get("entered_at") or asof.isoformat(), exited_at=asof.isoformat(),
        trade_json=dict(state=state, exit=exit_px, reason=reason),
    ))


def kill_switch(conn, broker: UpstoxBroker | None, mode: str, ltps: dict | None = None) -> dict:
    """Cancel pending, flatten, mode OFF, armed false. Caller holds the DB lock."""
    ltps = ltps or {}
    flattened = []
    cancelled = []
    if mode == "LIVE" and broker is not None:
        try:
            cancelled = broker.cancel_pending()
        except Exception as e:
            audit(conn, "kill_cancel_error", str(e))
        try:
            rec = broker.reconcile()
            for p in rec.get("positions") or []:
                qty = int(p.get("quantity") or 0)
                if qty == 0:
                    continue
                side = "LONG" if qty > 0 else "SHORT"
                ikey = p.get("instrument_token")
                try:
                    broker.flatten_market(instrument_token=ikey, side=side, lots=abs(qty) if abs(qty) <= 1 else 1)
                    flattened.append(ikey)
                except Exception as e:
                    audit(conn, "kill_flatten_error", dict(instrument=ikey, error=str(e)))
        except Exception as e:
            audit(conn, "kill_positions_error", str(e))
    # PAPER (and LIVE bookkeeping): mark open plans closed at LTP.
    today = now_ist().date().isoformat()
    plans = conn.execute("SELECT * FROM daily_plans WHERE session_date=?", (today,)).fetchall()
    for p in plans:
        pos = p["open_position"]
        if not pos:
            continue
        try:
            pos = json.loads(pos)
        except (TypeError, json.JSONDecodeError):
            continue
        if not pos:
            continue
        ltp = ltps.get(p["symbol"]) or p["ltp"] or pos.get("last_price") or pos.get("entry")
        upsert_trade(conn, dict(
            session_date=today, symbol=p["symbol"], contract=p["contract"],
            mode=mode if mode in ("PAPER", "LIVE") else "PAPER",
            side=pos.get("side"), lots=1, entry_price=pos.get("entry"),
            exit_price=ltp, stop_price=pos.get("stop"), target_price=pos.get("target"),
            exit_reason="KILL", gross_pnl=None, costs=None, net_pnl=None,
            entered_at=None, exited_at=iso_now(),
            trade_json=dict(kill=True, position=pos, ltp=ltp),
        ))
        upsert_plan(conn, dict(
            session_date=today, symbol=p["symbol"], contract=p["contract"],
            instrument_key=p["instrument_key"], bias=p["bias"], status="killed",
            trigger_price=p["trigger_price"], stop_price=p["stop_price"],
            be_price=p["be_price"], target_price=p["target_price"], atr14=p["atr14"],
            ltp=ltp, open_position=None, plan_json=p["plan_json"],
        ))
        flattened.append(p["symbol"])
    kv_set(conn, "mode", "OFF")
    kv_set(conn, "armed", "0")
    audit(conn, "kill", dict(cancelled=cancelled, flattened=flattened, previous_mode=mode))
    return dict(cancelled=cancelled, flattened=flattened, mode="OFF", armed=False)


def run_tick(asof: dt.datetime | None = None, fetch: bool = True, eod: bool = False) -> dict:
    asof = asof or now_ist()
    LEDGER.mkdir(parents=True, exist_ok=True)
    fetch = fetch and bool(os.environ.get("UPSTOX_ANALYTICS_TOKEN"))
    engine = Engine(LEDGER, asof, fetch=fetch)
    results = engine.evaluate()
    engine.persist(results, emit=False)
    session_d = session_date_for(engine)
    notes = []
    with session(exclusive=True) as conn:
        default_kv(conn)
        mode = kv_get(conn, "mode", "PAPER") or "PAPER"
        armed = (kv_get(conn, "armed", "1") or "1") in ("1", "true", "True")
        persist_ideas(conn, engine, results, session_d, mode)
        if mode == "PAPER":
            # persist_ideas already wrote PAPER trades from simulate_day.
            pass
        elif mode == "LIVE":
            token, _ = load_token(conn)
            if not token:
                notes.append("LIVE skipped: no trading token")
            elif not live_enabled():
                notes.append("LIVE skipped: MCX_LIVE_ENABLED is not true")
            else:
                broker = UpstoxBroker(token)
                notes.extend(manage_live(conn, engine, results, session_d, broker, armed=armed))
        kv_set(conn, "last_tick_at", asof.isoformat())
        kv_set(conn, "session_date", session_d.isoformat())
        kv_set(conn, "worker_notes", notes)
        if eod:
            audit(conn, "eod", dict(session=session_d.isoformat(), notes=notes))
        summary_mode = mode if mode in ("PAPER", "LIVE") else "PAPER"
        summary = trade_summary(conn, summary_mode, asof.date().isoformat())
    return dict(mode=mode, session_date=session_d.isoformat(), notes=notes, summary=summary,
                log=engine.log)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["tick", "eod"], default="tick")
    ap.add_argument("--asof")
    ap.add_argument("--no-fetch", action="store_true")
    a = ap.parse_args()
    asof = parse_asof(a.asof) if a.asof else now_ist()
    out = run_tick(asof=asof, fetch=not a.no_fetch, eod=(a.mode == "eod"))
    print(json.dumps(out, default=str))


if __name__ == "__main__":
    main()
