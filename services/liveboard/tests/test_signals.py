"""Signal book: recorded once, then pending / triggered / target / stop / expired."""

from liveboard.app import app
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
    # zones board stays registered ahead of the symbol route
    assert paths.index("/api/zones/board") < paths.index("/api/zones/{sym}")


def test_signal_is_kept_and_can_hit_the_target():
    # One name, so it is the whole board. Lookback 1 so a short series has swings.
    times = _times(12)
    rows = [
        (10.0, 11.0, 9.6, 10.6),
        (10.6, 12.0, 10.4, 11.7),
        (11.7, 11.8, 10.8, 11.0),
        (11.0, 11.1, 9.4, 9.7),   # down candle, later the bullish order block
        (9.7, 12.8, 9.6, 12.4),   # breaks the swing high
        (12.4, 12.6, 12.0, 12.2),
        (12.0, 12.1, 10.3, 11.6),  # trades into the block; close is not a reaction yet
        (11.6, 13.0, 10.5, 12.9),  # closes back up through the entry and tags the target
        (12.9, 13.0, 12.6, 12.8),
    ]
    candles = [_bar(times[i], *rows[i]) for i in range(len(rows))]
    book = {"AAA": {"open": 10.0, "adr": 4.0, "prev": {"high": 14.5, "low": 8.0, "close": 10.0}, "candles": candles}}
    cfg = {"swing_lookback": 1, "displacement_mult": 1.2, "min_zone_mult": 0.05, "fvg_min_mult": 5, "top_n": 10}
    signals = run_session(book, "2026-12-04", cfg)
    assert signals, "expected a recorded signal"
    sig = signals[0]
    assert sig["symbol"] == "AAA"
    assert sig["side"] == "bullish"
    assert sig["grade"] in ("A", "B")
    assert sig["status"] == "target hit"
    # It is still in the book after the entry bar.
    assert len(signals) == 1
    totals = summary(signals)
    assert totals["count"] == 1 and totals["wins"] == 1 and totals["open"] == 0


def test_pending_signal_expires_after_an_hour():
    sig = {
        "status": "pending",
        "status_time": "10:00",
        "time": "10:00",
        "expire_at": "11:00",
        "side": "bullish",
        "entry": 100.0,
        "stop": 98.0,
        "target": 104.0,
        "zone": {"top": 100.0, "bottom": 99.0},
        "trigger_time": None,
    }
    # Still inside the zone, but the close is not a bullish reaction.
    advance(sig, {"t": "10:05", "o": 100.2, "h": 100.4, "l": 99.6, "c": 99.8}, "10:05")
    assert sig["status"] == "pending"
    advance(sig, {"t": "11:00", "o": 100.2, "h": 100.4, "l": 99.7, "c": 99.9}, "11:00")
    assert sig["status"] == "expired"


def test_triggered_trade_stops_out_and_a_second_name_is_not_required():
    sig = {
        "status": "pending",
        "status_time": "10:00",
        "time": "10:00",
        "expire_at": "11:00",
        "side": "bearish",
        "entry": 50.0,
        "stop": 51.0,
        "target": 47.0,
        "zone": {"top": 51.5, "bottom": 50.0},
        "trigger_time": None,
    }
    # Trades up to the entry and closes back down.
    advance(sig, {"t": "10:05", "o": 50.4, "h": 50.6, "l": 49.8, "c": 49.9}, "10:05")
    assert sig["status"] == "triggered"
    advance(sig, {"t": "10:10", "o": 49.9, "h": 51.2, "l": 49.5, "c": 50.8}, "10:10")
    assert sig["status"] == "stop hit"


def test_session_closes_open_signals_at_1515():
    sig = {
        "status": "triggered",
        "status_time": "14:40",
        "time": "14:40",
        "expire_at": "15:40",
        "side": "bullish",
        "entry": 10.0,
        "stop": 9.0,
        "target": 12.0,
        "zone": {"top": 10.0, "bottom": 9.5},
        "trigger_time": "14:45",
    }
    advance(sig, {"t": "15:15", "o": 10.4, "h": 10.6, "l": 10.2, "c": 10.5}, "15:15")
    assert sig["status"] == "expired"
