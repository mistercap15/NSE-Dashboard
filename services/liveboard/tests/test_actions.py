"""Action rows: one state per top-10 name."""

from liveboard.zones.actions import build_actions, decide


def _zone():
    return {"top": 100.0, "bottom": 98.0, "kind": "fvg", "t": "10:00"}


def _plan(rr=2.0):
    return {"entry": 100.0, "stop": 97.0, "target": 106.0, "rr": rr, "valid_until": "14:30"}


def test_before_0945_every_row_waits():
    times = ["09:15", "09:20", "09:25", "09:30", "09:35", "09:40"]
    px = [10.0, 10.2, 10.4, 10.6, 10.8, 11.0]
    candles = [
        {"t": t, "o": p - 0.05, "h": p + 0.05, "l": p - 0.08, "c": p}
        for t, p in zip(times, px)
    ]
    book = {"AAA": {"open": 10.0, "adr": 1.0, "prev": {"high": 12, "low": 9, "close": 10}, "candles": candles}}
    rows = build_actions(book, "2026-12-08", "09:40", [])
    assert len(rows) == 1
    row = rows[0]
    assert row["symbol"] == "AAA" and row["side"] == "long"
    assert row["state"] == "WAIT" and row["reason"] == "Zones still forming"
    assert row["plan"] is None
    assert row["updated_at"] == "09:40"
    assert "pullback_zone" in row and "deep_zone" in row


def test_states_follow_distance_and_the_clock():
    zone, plan = _zone(), _plan()
    plan["zone"] = zone
    state, reason, published = decide("09:20", "long", 100.0, 10.0, zone, None, plan, False, None)
    assert state == "WAIT" and reason == "Zones still forming" and published is None

    state, reason, _ = decide("10:30", "long", 110.0, 10.0, zone, None, plan, False, None)
    assert state == "WAIT" and "ADR" in reason

    state, reason, published = decide("10:30", "long", 102.0, 10.0, zone, None, plan, False, None)
    assert state == "WATCH" and published["entry"] == 100.0
    assert reason.startswith("Place a limit")

    state, reason, _ = decide("10:30", "long", 100.2, 10.0, zone, None, plan, False, None)
    assert state == "ENTER" and reason.startswith("Price is at the limit")

    bad = _plan(1.0)
    bad["zone"] = zone
    state, reason, _ = decide("10:30", "long", 102.0, 10.0, zone, None, bad, False, None)
    assert state == "AVOID" and "1.2" in reason

    state, reason, _ = decide("10:30", "long", 96.0, 10.0, zone, None, plan, False, None)
    assert state == "AVOID" and reason == "Price is through the stop"

    state, reason, _ = decide("10:30", "long", 102.0, 10.0, zone, None, plan, True, None)
    assert state == "AVOID" and reason == "Zone broken"

    state, reason, _ = decide("14:30", "long", 102.0, 10.0, zone, None, plan, False, None)
    assert state == "AVOID" and reason == "No new entries after 14:30"

    far = {"top": 80.0, "bottom": 78.0}
    far_plan = {"entry": 80.0, "stop": 77.0, "target": 90.0, "rr": 3.0, "valid_until": "14:30", "zone": far}
    state, reason, _ = decide("10:30", "long", 102.0, 10.0, zone, far, far_plan, False, None)
    assert state == "AVOID" and reason == "No valid plan"

    trade = {"status": "filled", "entry": 100.0, "stop": 97.0, "target": 106.0, "rr": 2.0, "side": "bullish"}
    state, reason, published = decide("14:45", "long", 103.0, 10.0, zone, None, plan, False, trade)
    assert state == "IN_TRADE"
    assert reason == "In trade: +1.0R"
    assert published["valid_until"] == "15:15"
