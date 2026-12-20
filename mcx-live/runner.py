#!/usr/bin/env python3
"""Persistent intraday paper-trading engine: MCX GOLDM + SILVERM prior-day breakout (T2-B1).

Usage:
  python3 runner.py --mode check    # process newly completed 15m bars; prints new events or NO_EVENT
  python3 runner.py --mode status   # contracts, bias, trigger levels, stop distance, positions, P&L
  python3 runner.py --mode eod      # square off / finalize session, print daily recap
Options:
  --asof "YYYY-MM-DD HH:MM"   pretend the clock is this IST time (replay / dry run)
  --dir PATH                  ledger directory (default: this folder). Use another dir for dry runs.
  --no-fetch                  do not call Upstox; use cached/seed bars only
  --start YYYY-MM-DD          first session the ledger tracks (default 2026-12-21)
Paper trading only: never places orders.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import json
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import feed  # noqa: E402
from feed import IST, SPEC, now_ist  # noqa: E402
from strategy import simulate_day, costs, SLIP_TICKS  # noqa: E402

SYMBOLS = ["GOLDM", "SILVERM"]
DEFAULT_START = "2026-12-21"
TRADE_COLS = ["symbol", "session", "contract", "side", "signal_bar", "entry_bar", "entry", "entry_fill",
              "init_stop", "be_armed", "risk_pts", "target", "exit_bar", "exit_time", "exit", "exit_fill",
              "exit_reason", "gross", "cost", "net", "R"]


# ------------------------------------------------------------------ helpers
def parse_asof(s: str | None) -> dt.datetime:
    if not s:
        return now_ist()
    t = pd.Timestamp(s)
    t = t.tz_localize(IST) if t.tzinfo is None else t.tz_convert(IST)
    return t.to_pydatetime()


def load_state(d: Path) -> dict:
    p = d / "state.json"
    if p.exists():
        return json.loads(p.read_text())
    return dict(version=1, strategy="MCX GOLDM+SILVERM T2-B1 prior-day breakout (be1.5_full2.5R)",
                start_session=DEFAULT_START, symbols={}, emitted_events=[], sessions={}, created=now_ist().isoformat())


def save_state(d: Path, st: dict) -> None:
    st["updated"] = now_ist().isoformat()
    tmp = d / "state.json.tmp"
    tmp.write_text(json.dumps(st, indent=2, default=str))
    tmp.replace(d / "state.json")


def write_trades(d: Path, trades: list[dict]) -> None:
    tmp = d / "trades.csv.tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=TRADE_COLS)
        w.writeheader()
        for t in sorted(trades, key=lambda x: (x["session"], x["symbol"])):
            w.writerow({k: t.get(k) for k in TRADE_COLS})
    tmp.replace(d / "trades.csv")


def read_trades(d: Path) -> list[dict]:
    p = d / "trades.csv"
    if not p.exists():
        return []
    with open(p) as f:
        return list(csv.DictReader(f))


def next_weekday(d: dt.date) -> dt.date:
    d = d + dt.timedelta(days=1)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def _nth_sunday(y, m, n):
    d = dt.date(y, m, 1)
    d += dt.timedelta(days=(6 - d.weekday()) % 7)
    return d + dt.timedelta(days=7 * (n - 1))


def winter_session(d: dt.date) -> bool:
    """MCX evening close follows US clock: winter (US standard time) last 15m bar 23:45,
    summer (US DST, 2nd Sun Mar .. 1st Sun Nov) last bar 23:15 - as seen in the backtest data."""
    return not (_nth_sunday(d.year, 3, 2) <= d < _nth_sunday(d.year, 11, 1))


def session_complete(bars: pd.DataFrame, d: dt.date, asof: dt.datetime) -> bool:
    """Session d is over once its final bar is complete. Data-driven, with a clock fallback."""
    if len(bars):
        last_start = bars.index[-1]
        lm = last_start.hour * 60 + last_start.minute
        final = 23 * 60 + 45 if winter_session(d) else 23 * 60 + 15
        if lm >= final and pd.Timestamp(asof) >= last_start + pd.Timedelta(minutes=15):
            return True  # final bar of a normal / evening session is complete
    # clock fallback: latest possible close is 00:00 (winter); morning-only sessions end 17:00
    end_of_day = dt.datetime.combine(d + dt.timedelta(days=1), dt.time(0, 20), IST)
    if asof >= end_of_day:
        return True
    if len(bars) and bars.index[-1].hour * 60 + bars.index[-1].minute <= 16 * 60 + 45 and \
            asof >= dt.datetime.combine(d, dt.time(17, 20), IST) and bars.index[0].hour < 17:
        return True
    return False


def fmt(x, nd=0):
    if x is None:
        return "-"
    return f"{x:,.{nd}f}"


# ------------------------------------------------------------------ core
class Engine:
    def __init__(self, ledger: Path, asof: dt.datetime, fetch: bool = True):
        self.ledger = ledger
        self.asof = asof
        self.fetch = fetch
        self.log: list[str] = []
        self.state = load_state(ledger)
        self.data = {}
        for s in SYMBOLS:
            if fetch:
                feed.refresh(s, asof, self.log)
            self.data[s] = feed.build(s, asof)

    # sessions to evaluate: trading sessions (weekdays) from start to current
    def sessions(self) -> list[dt.date]:
        start = dt.date.fromisoformat(self.state.get("start_session", DEFAULT_START))
        today = self.asof.date()
        known = set()
        for s in SYMBOLS:
            known |= set(self.data[s]["dates"])
        out = []
        d = start
        while d <= today:
            if d.weekday() < 5:
                out.append(d)
            d += dt.timedelta(days=1)
        return out

    def day_bars(self, sym: str, d: dt.date, contract: str | None) -> pd.DataFrame:
        B = self.data[sym]
        if contract is None or contract not in B["bars"]:
            return pd.DataFrame(columns=["open", "high", "low", "close"])
        b = B["bars"][contract]
        return b[b.index.date == d]

    def evaluate(self) -> dict:
        results = {}
        for d in self.sessions():
            for sym in SYMBOLS:
                B = self.data[sym]
                plan = feed.plan_for(B, d)
                bars = self.day_bars(sym, d, plan.get("contract_expiry"))
                if d not in B["dates"] and len(bars) == 0:
                    # session without data: either not started yet, holiday, or feed lag
                    started = self.asof >= dt.datetime.combine(d, dt.time(9, 20), IST)
                    over = self.asof >= dt.datetime.combine(d + dt.timedelta(days=1), dt.time(0, 20), IST)
                    results[(sym, d)] = dict(symbol=sym, session=d.isoformat(), plan=plan, bars=bars,
                                             sim=dict(state="NO_DATA" if started else "NOT_STARTED", events=[]),
                                             session_over=over, missing=True)
                    continue
                over = session_complete(bars, d, self.asof)
                # engine requires >= 20 bars for a session to count; short/odd sessions still simulated if present
                sim = simulate_day(plan, bars, over, eod_bar=self.eod_bar_for(bars, d))
                if over and sim["state"] == "OPEN":
                    # session finished but position still open (e.g. odd bar count) -> close at last bar close
                    sim = self._force_close(sim, bars, plan)
                results[(sym, d)] = dict(symbol=sym, session=d.isoformat(), plan=plan, bars=bars, sim=sim,
                                         session_over=over, missing=False)
        return results

    def eod_bar_for(self, bars: pd.DataFrame, d: dt.date):
        """Scheduled time-exit bar start = second-to-last bar of the session (backtest xbar = n-2)."""
        if not len(bars):
            return None
        evening_only_closed_morning = False
        if bars.index[0].hour < 17:
            morning_end = bars.index[-1].hour * 60 + bars.index[-1].minute <= 16 * 60 + 45
            if morning_end and self.asof >= dt.datetime.combine(d, dt.time(17, 20), IST):
                return pd.Timestamp(dt.datetime.combine(d, dt.time(16, 30), IST))  # morning-only session
        hh, mm = (23, 30) if winter_session(d) else (23, 0)
        return pd.Timestamp(dt.datetime.combine(d, dt.time(hh, mm), IST))

    def _force_close(self, sim, bars, plan):
        pos = sim["position"]
        tdir = pos["dir"]
        sym = plan["symbol"]
        mult, tick = SPEC[sym]["mult"], SPEC[sym]["tick"]
        px = float(bars.close.iloc[-1])
        ent = pos["entry"]
        slip = SLIP_TICKS * tick
        ent_f, px_f = ent + tdir * slip, px - tdir * slip
        gross = (px_f - ent_f) * tdir * mult
        cost = costs(ent_f, 1, mult, tdir == 1, 1) + costs(px_f, 1, mult, tdir == -1, 1)
        net = gross - cost
        tb = bars.index[-1]
        sim["trade"] = dict(symbol=sym, session=plan["session"], contract=plan.get("contract_expiry"), side=pos["side"],
                            signal_bar=pos["signal_bar"], entry_bar=pos["entry_bar"], entry=ent, entry_fill=round(ent_f, 2),
                            init_stop=round(pos["init_stop"], 2), be_armed=pos["be_armed"], risk_pts=round(pos["risk"], 2),
                            target=round(pos["target"], 2), exit_bar=tb.isoformat(),
                            exit_time=(tb + pd.Timedelta(minutes=15)).isoformat(), exit=px, exit_fill=round(px_f, 2),
                            exit_reason="EOD", gross=round(gross, 2), cost=round(cost, 2), net=round(net, 2),
                            R=round(net / (pos["risk"] * mult), 3))
        sim["events"].append(dict(type="EXIT_EOD", bar=tb.isoformat(),
                                  text=f"EXIT {sym} {pos['side']} EOD SQUARE-OFF @ {px:.0f} | entry {ent:.0f} | net Rs {net:,.0f}"))
        sim["state"] = "CLOSED"
        sim["position"] = None
        return sim

    def persist(self, results: dict, emit: bool) -> list[str]:
        st = self.state
        emitted = set(st.get("emitted_events", []))
        new_lines = []
        trades = []
        for (sym, d), r in sorted(results.items(), key=lambda kv: (kv[0][1], kv[0][0])):
            sim, plan, bars = r["sim"], r["plan"], r["bars"]
            ss = st["symbols"].setdefault(sym, {})
            ss[d.isoformat()] = dict(
                contract_expiry=plan.get("contract_expiry"), instrument_key=plan.get("instrument_key"),
                prior_day=plan.get("prior_day"), bias=plan.get("bias_label"),
                trigger=plan.get("trigger"), prior_high=plan.get("prior_high"), prior_low=plan.get("prior_low"),
                atr=plan.get("atr"), stop=plan.get("stop"), state=sim["state"],
                position=sim.get("position"), bars_seen=int(len(bars)),
                notes=[ev["text"] for ev in sim.get("events", []) if ev["type"].startswith("SKIP")],
                last_bar=bars.index[-1].isoformat() if len(bars) else None,
                session_over=bool(r["session_over"]))
            if sim.get("trade"):
                trades.append(sim["trade"])
            for ev in sim.get("events", []):
                if ev["type"] not in ("ENTRY", "SL_TO_BE", "EXIT_SL", "EXIT_BE", "EXIT_TP", "EXIT_EOD"):
                    continue  # skipped-signal diagnostics stay in state, not in check output
                eid = f"{sym}|{d.isoformat()}|{ev['type']}|{ev['bar']}"
                if eid not in emitted:
                    emitted.add(eid)
                    new_lines.append(ev["text"])
        st["emitted_events"] = sorted(emitted)
        write_trades(self.ledger, trades)
        save_state(self.ledger, st)
        return new_lines if emit else []

    # ---------------------------------------------------------- upcoming plan
    def upcoming_session(self) -> dt.date:
        today = self.asof.date()
        if today.weekday() >= 5:
            return next_weekday(today)
        # weekday: if today's session is over (all symbols), show next weekday
        done = True
        for s in SYMBOLS:
            B = self.data[s]
            e = feed.active_contract_for(B, today)
            bars = self.day_bars(s, today, e)
            if not session_complete(bars, today, self.asof):
                done = False
        if done:
            return next_weekday(today)
        return today


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["check", "status", "eod"], required=True)
    ap.add_argument("--asof")
    ap.add_argument("--dir", default=str(HERE))
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--start")
    a = ap.parse_args()
    ledger = Path(a.dir)
    ledger.mkdir(parents=True, exist_ok=True)
    lockf = open(ledger / ".lock", "w")
    fcntl.flock(lockf, fcntl.LOCK_EX)
    asof = parse_asof(a.asof)
    eng = Engine(ledger, asof, fetch=not a.no_fetch)
    if a.start:
        eng.state["start_session"] = a.start
    results = eng.evaluate()

    if a.mode == "check":
        lines = eng.persist(results, emit=True)
        print("\n".join(lines) if lines else "NO_EVENT")
        for m in eng.log:
            print("WARN", m, file=sys.stderr)
        return

    eng.persist(results, emit=False)
    trades = read_trades(ledger)
    cum = sum(float(t["net"]) for t in trades) if trades else 0.0

    if a.mode == "status":
        up = eng.upcoming_session()
        print(f"MCX T2-B1 paper trader | as of {asof.strftime('%a %d %b %Y %H:%M')} IST | plan for session {up.strftime('%a %d %b %Y')}")
        for sym in SYMBOLS:
            p = feed.plan_for(eng.data[sym], up)
            if not p.get("ok"):
                print(f"{sym}: plan unavailable ({p.get('reason')})")
                continue
            line = (f"{sym} {p['contract_expiry']} ({p['instrument_key']}) | bias {p['bias_label']} | "
                    f"prior {p['prior_day']}: H {fmt(p['prior_high'])} L {fmt(p['prior_low'])} C {fmt(p['prior_close'])} | "
                    f"EMA20 {fmt(p['ema20'])} EMA50 {fmt(p['ema50'])} | ATR14 {fmt(p['atr'])} | 0.35xATR {fmt(p['stop_dist_from_level'])}")
            if p["bias"] != 0:
                line += f" | trigger {p['trigger_rule']} @ {fmt(p['trigger'])} | stop {fmt(p['stop'])}"
            print(line)
        opens = []
        for (sym, d), r in results.items():
            if r["sim"].get("state") == "OPEN":
                pos = r["sim"]["position"]
                opens.append(f"  {sym} {d} {pos['side']} @ {fmt(pos['entry'])} SL {fmt(pos['stop'])}{' (BE)' if pos['be_armed'] else ''} "
                             f"TP {fmt(pos['target'])} last {fmt(pos.get('last_price'))} MTM {fmt(pos.get('mtm_points'))} pts")
        print("Open positions:" if opens else "Open positions: none")
        for o in opens:
            print(o)
        wins = sum(1 for t in trades if float(t["net"]) > 0)
        print(f"Closed paper trades: {len(trades)} (wins {wins}) | cumulative net P&L Rs {cum:,.0f}")
        for m in eng.log:
            print("WARN", m)
        return

    if a.mode == "eod":
        today = asof.date()
        days = sorted({d for (_, d) in results})
        started = [d for d in days if asof >= dt.datetime.combine(d, dt.time(9, 0), IST)]
        target = started[-1] if started else None
        if target is None:
            print("No paper-trading sessions yet.")
            return
        print(f"EOD recap {target.strftime('%a %d %b %Y')} (as of {asof.strftime('%H:%M')} IST)")
        day_net = 0.0
        for sym in SYMBOLS:
            r = results.get((sym, target))
            if r is None:
                continue
            sim, plan = r["sim"], r["plan"]
            if not r["session_over"] and sim.get("state") == "OPEN":
                print(f"{sym}: session not finished yet - position still OPEN (run eod after close)")
                continue
            if sim.get("trade"):
                t = sim["trade"]
                day_net += float(t["net"])
                print(f"{sym}: {t['side']} {fmt(t['entry'])} -> {fmt(t['exit'])} ({t['exit_reason']}) | net Rs {float(t['net']):,.0f}")
            else:
                why = {"WAITING": "no breakout", "NO_TRADE": "no-trade bias" if plan.get("bias", 0) == 0 else plan.get("reason", ""),
                       "NO_ENTRY_TOO_LATE": "breakout too late", "SIGNAL_PENDING_ENTRY": "signal without entry",
                       "NO_DATA": "no data", "NOT_STARTED": "not started"}.get(sim.get("state"), sim.get("state"))
                print(f"{sym}: no trade ({why}) | bias {plan.get('bias_label', '-')}")
        tt = [t for t in trades if t["session"] == target.isoformat()]
        print(f"Day net Rs {sum(float(t['net']) for t in tt):,.0f} | cumulative net Rs {cum:,.0f} over {len(trades)} trades")
        return


if __name__ == "__main__":
    main()
