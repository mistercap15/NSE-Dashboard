"""T2-B1 strategy parity: stop 0.35 ATR, BE 1.5R, TP 2.5R, EOD, costs."""
from __future__ import annotations

from feed import SPEC
from strategy import SLIP_TICKS, costs, simulate_day
from tests.helpers import long_plan, make_bars


def test_stop_is_035_atr():
    plan = long_plan(trigger=100000, atr=1000)
    assert plan["stop"] == 100000 - 0.35 * 1000


def test_costs_goldm_round_trip_matches_formula():
    spec = SPEC["GOLDM"]
    entry, exit_px = 100001.0, 101000.0  # already slipped fills
    c_buy = costs(entry, 1.0, spec["mult"], True, 1)
    c_sell = costs(exit_px, 1.0, spec["mult"], False, 1)
    tv_b = entry * spec["mult"]
    brok = 20.0
    exch = tv_b * 0.000021
    sebi = tv_b * 1e-6
    gst = 0.18 * (brok + exch + sebi)
    stamp = tv_b * 0.00002
    assert abs(c_buy - (brok + exch + sebi + gst + stamp)) < 1e-9
    tv_s = exit_px * spec["mult"]
    ctt = tv_s * 0.0001
    exch_s = tv_s * 0.000021
    sebi_s = tv_s * 1e-6
    gst_s = 0.18 * (brok + exch_s + sebi_s)
    assert abs(c_sell - (brok + exch_s + sebi_s + gst_s + ctt)) < 1e-9


def test_long_breakout_enters_next_open_and_hits_target():
    plan = long_plan()
    # risk from entry 100200 vs stop 99650 = 550; TP = 100200 + 2.5*550 = 101575
    bars = make_bars(plan["session"], [
        (9, 0, 99900, 99950, 99850, 99920),
        (9, 15, 99920, 100150, 99900, 100100),  # close > prior high
        (9, 30, 100200, 100250, 100100, 100220),  # entry bar
        (9, 45, 100220, 101600, 100200, 101500),  # TP
        (10, 0, 101500, 101520, 101400, 101450),
    ])
    sim = simulate_day(plan, bars, session_over=False)
    assert sim["state"] == "CLOSED"
    t = sim["trade"]
    assert t["side"] == "LONG"
    assert t["entry"] == 100200
    assert t["exit_reason"] == "TP"
    slip = SLIP_TICKS * SPEC["GOLDM"]["tick"]
    assert t["entry_fill"] == round(100200 + slip, 2)
    # net within a paisa of recomputed costs
    spec = SPEC["GOLDM"]
    ent_f = 100200 + slip
    px_f = t["exit"] - slip
    gross = (px_f - ent_f) * spec["mult"]
    cost = costs(ent_f, 1, spec["mult"], True, 1) + costs(px_f, 1, spec["mult"], False, 1)
    assert abs(t["gross"] - round(gross, 2)) < 0.011
    assert abs(t["cost"] - round(cost, 2)) < 0.011
    assert abs(t["net"] - round(gross - cost, 2)) < 0.011


def test_stop_checked_before_target():
    plan = long_plan()
    bars = make_bars(plan["session"], [
        (9, 15, 99920, 100150, 99900, 100100),
        (9, 30, 100200, 100250, 100100, 100220),
        (9, 45, 100220, 101800, 99600, 100000),  # both SL and TP in range; stop first
    ])
    sim = simulate_day(plan, bars, session_over=False)
    assert sim["trade"]["exit_reason"] == "SL"
    assert sim["trade"]["exit"] == plan["stop"]


def test_breakeven_arms_at_1_5r_then_be_stop():
    plan = long_plan()
    # entry 100200, stop 99650, risk 550, 1.5R = 101025, BE stop = 100200
    bars = make_bars(plan["session"], [
        (9, 15, 99920, 100150, 99900, 100100),
        (9, 30, 100200, 100250, 100100, 100220),
        (9, 45, 100220, 101100, 100200, 101050),  # touches 1.5R, not 2.5R
        (10, 0, 101000, 101010, 100150, 100180),  # tags BE stop
    ])
    sim = simulate_day(plan, bars, session_over=False)
    assert any(e["type"] == "SL_TO_BE" for e in sim["events"])
    assert sim["trade"]["exit_reason"] == "BE"
    assert sim["trade"]["be_armed"] is True
    assert sim["trade"]["exit"] == 100200


def test_eod_square_off_on_second_to_last_bar():
    plan = long_plan()
    bars = make_bars(plan["session"], [
        (9, 15, 99920, 100150, 99900, 100100),
        (9, 30, 100200, 100250, 100100, 100220),
        (23, 15, 100300, 100400, 100250, 100350),
        (23, 30, 100350, 100360, 100300, 100340),  # xbar when session_over (n-2)
        (23, 45, 100340, 100350, 100330, 100345),
    ])
    sim = simulate_day(plan, bars, session_over=True)
    assert sim["state"] == "CLOSED"
    assert sim["trade"]["exit_reason"] == "EOD"
    assert sim["trade"]["exit"] == 100340


def test_simulate_day_is_idempotent():
    plan = long_plan()
    bars = make_bars(plan["session"], [
        (9, 15, 99920, 100150, 99900, 100100),
        (9, 30, 100200, 100250, 100100, 100220),
        (9, 45, 100220, 101600, 100200, 101500),
    ])
    a = simulate_day(plan, bars, False)
    b = simulate_day(plan, bars, False)
    assert a["trade"] == b["trade"]


def test_no_trade_when_bias_flat():
    plan = long_plan()
    plan["bias"] = 0
    plan["ok"] = True
    bars = make_bars(plan["session"], [(9, 15, 1, 1, 1, 1)])
    sim = simulate_day(plan, bars, False)
    assert sim["state"] == "NO_TRADE"


def test_risk_above_atr_skips_and_can_take_later_breakout():
    plan = long_plan()
    # first breakout gaps so risk > ATR (atr=1000): entry 101000, stop 99650, risk 1350
    bars = make_bars(plan["session"], [
        (9, 15, 99920, 100150, 99900, 100100),
        (9, 30, 101000, 101050, 100900, 101010),  # skip
        (9, 45, 100800, 100850, 100700, 100820),  # still above trigger? close 100820 > 100000
        (10, 0, 100200, 100250, 100150, 100220),  # later entry with valid risk
        (10, 15, 100220, 101600, 100200, 101500),
    ])
    sim = simulate_day(plan, bars, False)
    assert any(e["type"] == "SKIP_SIGNAL" for e in sim["events"])
    assert sim["state"] == "CLOSED"
    assert sim["trade"]["entry"] == 100200
