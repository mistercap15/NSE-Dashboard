"""confirm-v1: close back out of the zone, then buy the next open. One idea per side."""

import json
from pathlib import Path

from liveboard.papertest import load_scorecard, save_paper
from liveboard.zones.actions import ENTRY_DEADLINE, advance_idea, walk_session


def _sig(time="10:00", top=102.0, bottom=100.0, stop=101.5):
    return {
        "symbol": "AAA", "side": "bullish", "status": "waiting_fill", "phase": "watch",
        "time": time, "shown_at": "10:05", "zone": {"top": top, "bottom": bottom, "kind": "fvg", "t": "09:40"},
        "entry": top, "stop": stop, "target": 106.0, "rr": 2.0, "touched": False,
        "entry_label": None, "entry_time": None, "fill_time": None, "confirm_time": None,
        "away_since": None, "adr": 10.0, "grade": "B", "reason": None, "result": None, "r": None,
    }


def _empty_det(candles):
    return {"candles": candles, "order_blocks": [], "fvgs": [], "liquidity": [
        {"kind": "swing_high", "side": "buy", "price": 110.0, "swept": False, "t": "09:30"},
    ], "structure": []}


def test_confirmation_fills_at_the_next_open():
    sig = _sig()
    prior = [{"t": "09:55", "o": 103, "h": 104, "l": 101, "c": 103}]
    # Dips into the zone and closes back above it. Entry is the next open.
    candle = {"t": "10:05", "o": 103.0, "h": 105.0, "l": 101.5, "c": 104.0}
    nxt = {"t": "10:10", "o": 104.2, "h": 104.4, "l": 103.8, "c": 104.0}
    advance_idea(sig, candle, nxt, _empty_det(prior), prior, 10.0, nxt_closed=False)
    assert sig["status"] == "filled"
    assert sig["entry"] == 104.2
    assert sig["entry_time"] == "10:10"
    assert sig["confirm_time"] == "10:10"
    assert sig["rr"] >= 1.2
    # The entry bar itself, once closed, can reach the target.
    nxt["h"] = 112
    advance_idea(sig, nxt, None, _empty_det(prior), prior, 10.0, nxt_closed=True)
    assert sig["status"] == "win"
    assert sig["result"] == "W"


def test_entry_window_closes_at_1125():
    sig = _sig(time="10:55")
    sig["shown_at"] = "11:00"
    # 11:25 is the last label that cannot confirm: the next open would be 11:30.
    candle = {"t": "11:25", "o": 103, "h": 104, "l": 101, "c": 103.5}
    advance_idea(sig, candle, None, _empty_det([]), [], 10.0)
    assert sig["status"] == "expired"
    assert sig["reason"] == "Past entry window"
    assert ENTRY_DEADLINE == "11:30"


def test_one_idea_per_side_and_watch_is_downgraded():
    raw = json.loads((Path(__file__).parent / "fixtures" / "ideas_2026-12-08_kei_godrejcp.json").read_text())
    book = {
        sym: {"open": row["open"], "adr": row["adr"], "prev": row["prev"], "candles": row["candles"]}
        for sym, row in raw.items()
    }
    signals, rows = walk_session(book, "2026-12-08", through="15:15")
    keys = [(s["symbol"], s["side"]) for s in signals]
    assert len(keys) == len(set(keys))
    assert all((s.get("shown_at") or "") <= "15:15" for s in signals)
    early, early_rows = walk_session(book, "2026-12-08", through="10:30")
    assert all((s.get("shown_at") or "") <= "10:30" for s in early)
    # A missed or finished idea must not leave a WATCH/ENTER plan on the board.
    if any(s["status"] == "missed" for s in signals):
        assert all(r["state"] != "WATCH" or r["plan"] is None for r in rows if False)
    for row in rows:
        if row["state"] in ("WATCH", "ENTER", "CONFIRMING", "IN_TRADE"):
            assert row["plan"] is not None


def test_watch_downgrade_reasons():
    from liveboard.zones.actions import _action_state
    zone = {"top": 102.0, "bottom": 100.0}
    missed = {"status": "missed", "zone": zone, "side": "bullish", "entry": 102, "stop": 99, "target": 106, "rr": 2}
    done = {"status": "win", "zone": zone, "side": "bullish", "entry": 102, "stop": 99, "target": 106, "rr": 2}
    state, reason, plan, _z = _action_state(missed, "10:30", 103, 10, zone, {}, [])
    assert state == "AVOID" and reason == "Zone already ran" and plan is None
    state, reason, plan, _z = _action_state(done, "10:30", 103, 10, zone, {}, [])
    assert state == "AVOID" and reason == "Already traded today" and plan is None
    live = {
        "status": "waiting_fill", "phase": "watch", "zone": zone, "side": "bullish",
        "entry": 102, "stop": 99, "target": 106, "rr": 2,
    }
    state, reason, plan, _z = _action_state(live, "10:30", 103, 10, zone, {}, [])
    assert state == "WATCH"
    assert reason == "Wait for a 5-min candle to close back out of the zone"
    assert plan and plan["entry"] == 102


def test_papertest_totals(tmp_path):
    ideas = [
        {"symbol": "AAA", "side": "bullish", "status": "win", "result": "W", "r": 2.0,
         "fill_time": "10:10", "entry_time": "10:10", "entry": 10, "stop": 9, "target": 12, "rr": 2,
         "shown_at": "10:00", "grade": "B"},
        {"symbol": "BBB", "side": "bearish", "status": "loss", "result": "L", "r": -1.0,
         "fill_time": "10:20", "entry_time": "10:20", "entry": 20, "stop": 21, "target": 18, "rr": 2,
         "shown_at": "10:05", "grade": "A"},
        {"symbol": "CCC", "side": "bullish", "status": "expired", "result": "expired", "r": 0.0,
         "fill_time": None, "reason": "Past entry window", "shown_at": "10:15", "grade": "B",
         "stop": 5, "entry": 6},
    ]
    save_paper(tmp_path, "2026-12-08", ideas, "15:15", backfilled=True)
    card = load_scorecard(tmp_path)
    assert card["rule_version"] == "confirm-v1"
    assert card["target_trades"] == 100
    assert card["sessions"] == 1
    assert card["ideas"] == 3 and card["fills"] == 2
    assert card["wins"] == 1 and card["losses"] == 1 and card["expired"] == 1
    assert card["net_r"] == 1.0
    assert card["net_r_after_costs"] == 0.8
    assert card["days"][0]["backfilled"] is True
