"""Signal book: recorded once, then waiting_fill / filled / win / loss / missed / expired."""

from liveboard.app import app
from liveboard.zones.detect import analyze
from liveboard.zones.service import base_zones
from liveboard.zones.signals import advance, run_session, summary


def _bar(t, o, h, l, c):
    return {"t": t, "o": o, "h": h, "l": l, "c": c}


def _times(n, start_h=9, start_m=15):
    out = []
    h, m = start_h, start_m
    for _ in range(n):
        out.append(f"{h:02d}:{m:02d}")
        m += 5
        if m == 60:
            h, m = h + 1, 0
    return out


def test_routes_include_signals():
    paths = [getattr(r, "path", None) for r in app.routes]
    assert "/api/signals" in paths
    assert "/api/actions" in paths
    assert "/api/papertest" in paths
    # zones board stays registered ahead of the symbol route
    assert paths.index("/api/zones/board") < paths.index("/api/zones/{sym}")


def test_a_far_zone_is_not_an_idea_until_price_is_there():
    # Price leaves the base and never comes back within 0.3 ADR. No idea.
    times = _times(12)
    rows = [
        (10.0, 11.0, 9.8, 10.6),
        (10.6, 16.0, 10.4, 15.6),
        (15.6, 15.7, 12.0, 12.2),
        (12.2, 12.3, 9.9, 10.1),
        (10.1, 16.8, 10.0, 16.4),
        (16.4, 16.6, 15.8, 16.2),
        (16.2, 16.4, 15.4, 16.0),
        (16.0, 16.7, 15.6, 16.5),
        (16.5, 16.8, 16.0, 16.6),
    ]
    candles = [_bar(times[i], *rows[i]) for i in range(len(rows))]
    book = {"AAA": {"open": 10.0, "adr": 2.0, "prev": {"high": 18.0, "low": 8.0, "close": 10.0}, "candles": candles}}
    cfg = {"swing_lookback": 1, "displacement_mult": 1.2, "min_zone_mult": 0.05, "fvg_min_mult": 5, "top_n": 10}
    assert run_session(book, "2026-12-04", cfg) == []


def test_pending_signal_expires_after_an_hour():
    sig = {
        "status": "waiting_fill",
        "status_time": "10:05",
        "time": "10:00",
        "shown_at": "10:05",
        "expire_at": "11:00",
        "side": "bullish",
        "entry": 100.0,
        "stop": 98.0,
        "target": 104.0,
        "zone": {"top": 100.0, "bottom": 99.0},
        "approach": 0.0,
    }
    # Still above the limit.
    advance(sig, {"t": "10:05", "o": 101.0, "h": 101.4, "l": 100.6, "c": 101.2}, "10:05")
    assert sig["status"] == "waiting_fill"
    advance(sig, {"t": "11:00", "o": 100.4, "h": 100.6, "l": 100.2, "c": 100.5}, "11:00")
    assert sig["status"] == "expired"


def test_triggered_trade_stops_out_and_a_second_name_is_not_required():
    sig = {
        "status": "waiting_fill",
        "status_time": "10:05",
        "time": "10:00",
        "shown_at": "10:05",
        "expire_at": "11:00",
        "side": "bearish",
        "entry": 50.0,
        "stop": 51.0,
        "target": 47.0,
        "zone": {"top": 51.5, "bottom": 50.0},
        "approach": 0.0,
    }
    # Later bar touches the limit and does not reach the stop.
    advance(sig, {"t": "10:05", "o": 49.6, "h": 50.2, "l": 49.4, "c": 49.8}, "10:05")
    assert sig["status"] == "filled"
    advance(sig, {"t": "10:10", "o": 49.9, "h": 51.2, "l": 49.5, "c": 50.8}, "10:10")
    assert sig["status"] == "loss"


def test_deep_buy_zone_is_the_lowest_band_below_the_midpoint():
    # Session range 99 to 120, midpoint 109.5. The shallow gap nearest 118 is
    # above that line. The buy zone is the lower gap.
    det = {
        "candles": [
            {"t": "09:15", "o": 100, "h": 101, "l": 99, "c": 100},
            {"t": "09:35", "o": 112, "h": 120, "l": 111, "c": 118},
        ],
        "order_blocks": [],
        "fvgs": [
            {"side": "bullish", "t": "09:25", "top": 103.5, "bottom": 102.0, "filled": False},
            {"side": "bullish", "t": "09:35", "top": 111.0, "bottom": 108.0, "filled": False},
        ],
    }
    buy, sell = base_zones(det, adr=20)
    assert buy is not None
    assert buy["bottom"] == 102.0 and buy["top"] == 103.5
    assert buy["kind"] == "fvg"
    assert sell is None


def test_adjacent_gaps_merge_within_a_tenth_of_adr():
    det = {"candles": [{"t": "09:15", "h": 120, "l": 100, "o": 110, "c": 115}], "order_blocks": [], "fvgs": [
        {"side": "bullish", "t": "09:35", "top": 104, "bottom": 100, "filled": False},
        {"side": "bullish", "t": "09:40", "top": 106, "bottom": 104.5, "filled": False},
        {"side": "bullish", "t": "10:00", "top": 115, "bottom": 112, "filled": False},
    ]}
    # Session mid is 110. Gap of 0.5 is within 0.1 * ADR 10. The 112 gap is above the mid.
    buy, _ = base_zones(det, adr=10)
    assert buy["kind"] == "merged"
    assert buy["bottom"] == 100 and buy["top"] == 106
    assert len(buy["members"]) == 2


def test_dec7_base_zones_for_tataelxsi_and_lauruslabs():
    import json
    from pathlib import Path
    raw = json.loads((Path(__file__).parent / "fixtures" / "zones_2026-12-07_tata_laurus.json").read_text())

    def at(sym):
        rec = raw[sym]
        candles = [c for c in rec["candles"] if c["t"] <= "15:25"]
        det = analyze(candles, {"close": rec["prev_close"]})
        buy, _sell = base_zones(det, rec["adr"])
        return buy

    tata = at("TATAELXSI")
    laurus = at("LAURUSLABS")
    assert tata["kind"] == "fvg"
    assert abs(tata["bottom"] - 3964.0) < 0.2 and abs(tata["top"] - 3980.1) < 0.2
    assert laurus["kind"] == "merged"
    assert abs(laurus["bottom"] - 2641.7) < 0.2 and abs(laurus["top"] - 2655.3) < 0.2
    assert all(m["kind"] == "fvg" for m in laurus["members"])


def test_pending_clock_starts_on_approach_not_on_creation():
    sig = {
        "status": "waiting_fill",
        "status_time": "10:05",
        "time": "10:00",
        "shown_at": "10:05",
        "expire_at": None,
        "clock_started": None,
        "approach": 3.0,
        "side": "bullish",
        "entry": 100.0,
        "stop": 97.0,
        "target": 110.0,
        "zone": {"top": 100.0, "bottom": 98.0},
        "trigger_time": None,
    }
    # Still 10 points above the zone: more than 0.3 ADR (approach is 3).
    advance(sig, {"t": "10:30", "o": 112, "h": 113, "l": 111, "c": 112}, "10:30")
    assert sig["status"] == "waiting_fill" and sig["expire_at"] is None
    # Low comes within 3 points of 100.
    advance(sig, {"t": "11:00", "o": 104, "h": 105, "l": 102, "c": 103}, "11:00")
    assert sig["clock_started"] == "11:05" and sig["expire_at"] == "12:05"
    advance(sig, {"t": "12:00", "o": 103, "h": 104, "l": 102.5, "c": 103.5}, "12:00")
    assert sig["status"] == "expired" and sig["reason"] == "Left the zone"


def test_clock_does_not_expire_while_price_stays_near_the_zone():
    sig = {
        "status": "waiting_fill",
        "status_time": "10:05",
        "time": "10:00",
        "shown_at": "10:05",
        "expire_at": "11:05",
        "clock_started": "10:05",
        "approach": 5.0,
        "side": "bullish",
        "entry": 100.0,
        "stop": 97.0,
        "target": 110.0,
        "zone": {"top": 100.0, "bottom": 98.0},
        "reason": None,
    }
    # An hour later the close is still 2 points from the zone. Keep the idea.
    advance(sig, {"t": "11:00", "o": 102, "h": 103, "l": 101.5, "c": 102}, "11:00")
    assert sig["status"] == "waiting_fill"
    # Close leaves the approach band after the hour. Now it expires.
    advance(sig, {"t": "11:10", "o": 108, "h": 112, "l": 107, "c": 110}, "11:10")
    assert sig["status"] == "expired" and sig["reason"] == "Left the zone"


def test_same_candle_target_is_missed_and_does_not_count_as_a_win():
    sig = {
        "status": "waiting_fill",
        "time": "10:00",
        "shown_at": "10:05",
        "side": "bullish",
        "entry": 100.0,
        "stop": 98.0,
        "target": 104.0,
        "zone": {"top": 100.0, "bottom": 99.0},
        "approach": 0.0,
        "expire_at": None,
    }
    advance(sig, {"t": "10:00", "o": 101.0, "h": 105.0, "l": 99.5, "c": 104.2}, "10:00")
    assert sig["status"] == "missed"
    assert summary([sig])["wins"] == 0
    assert summary([sig])["missed"] == 1


def test_win_requires_a_fill_on_an_earlier_bar():
    sig = {
        "status": "waiting_fill",
        "time": "10:00",
        "shown_at": "10:05",
        "side": "bullish",
        "entry": 100.0,
        "stop": 98.0,
        "target": 104.0,
        "zone": {"top": 100.0, "bottom": 99.0},
        "approach": 0.0,
        "expire_at": "12:00",
    }
    advance(sig, {"t": "10:00", "o": 101.0, "h": 102.0, "l": 100.4, "c": 101.2}, "10:00")
    assert sig["status"] == "waiting_fill"
    advance(sig, {"t": "10:05", "o": 101.0, "h": 101.4, "l": 99.8, "c": 100.6}, "10:05")
    assert sig["status"] == "filled"
    assert sig["fill_time"] == "10:10"
    advance(sig, {"t": "10:10", "o": 100.6, "h": 104.4, "l": 100.4, "c": 104.1}, "10:10")
    assert sig["status"] == "win"
    assert summary([sig])["wins"] == 1
    assert summary([sig])["filled"] == 1


def test_signal_feed_walks_a_minute_once(monkeypatch):
    from liveboard.zones import signals as mod
    mod._PACK.clear()
    calls = {"n": 0}
    book = {"AAA": {"open": 10.0, "adr": 1.0, "prev": {}, "candles": []}}

    def fake(src, t, prev):
        calls["n"] += 1
        return book, "10:05"

    monkeypatch.setattr(mod, "book_from_source", fake)

    class Src:
        kind = "replay"
        minutes = ["09:15", "10:05"]

        def clamp(self, t):
            return t or self.minutes[-1]

    src = Src()
    first = mod.feed(src, "replay", "2026-12-08", "10:05", None, None)
    second = mod.feed(src, "replay", "2026-12-08", "10:05", None, None)
    assert calls["n"] == 1
    assert first["updated_at"] == "10:05"
    assert second["summary"] == first["summary"]


def test_session_closes_open_signals_at_1515():
    sig = {
        "status": "filled",
        "status_time": "14:45",
        "time": "14:40",
        "shown_at": "14:45",
        "expire_at": "15:40",
        "side": "bullish",
        "entry": 10.0,
        "stop": 9.0,
        "target": 12.0,
        "zone": {"top": 10.0, "bottom": 9.5},
        "fill_time": "14:45",
    }
    advance(sig, {"t": "15:15", "o": 10.4, "h": 10.6, "l": 10.2, "c": 10.5}, "15:15")
    assert sig["status"] == "expired"
