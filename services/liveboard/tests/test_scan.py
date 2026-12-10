"""SMC port, resample, and a recorded-session replay of the droplet scanner."""

import json

from liveboard.app import app
from liveboard.scan.bars import resample
from liveboard.scan.job import scan_session, write_scan, read_scan
from liveboard.scan.patterns import scan_patterns
from liveboard.scan.setups import find_setups


def test_routes_include_the_scan():
    paths = [getattr(r, "path", None) for r in app.routes]
    assert "/api/smc" in paths
    assert "/api/patterns" in paths


def test_resample_15m_uses_session_buckets():
    minutes = ["09:15", "09:16", "09:29", "09:30"]
    bars = {
        "09:15": [10, 11, 9, 10.5],
        "09:16": [10.5, 12, 10, 11],
        "09:29": [11, 11.5, 10.2, 10.4],
        "09:30": [10.4, 13, 10.4, 12.5],
    }
    rows = resample(minutes, bars, 15)
    assert [r["t"] for r in rows] == ["09:15", "09:30"]
    assert rows[0]["h"] == 12 and rows[0]["l"] == 9 and rows[0]["c"] == 10.4
    assert rows[1]["o"] == 10.4 and rows[1]["c"] == 12.5


def _ohlc(o, h, l, c, rows):
    rows.append({"t": f"{len(rows):02d}", "o": o, "h": h, "l": l, "c": c})


def test_long_setup_is_a_sweep_then_a_break_then_a_discount_zone():
    # Swing length 2 so the series can confirm pivots. The shape is a swing
    # low, a rally, a wick back through that low that closes back above it,
    # a close through the swing high, then a pullback into the zone.
    rows = []
    for _ in range(8):
        _ohlc(110, 112, 108, 110, rows)
    _ohlc(108, 109, 96, 100, rows)
    _ohlc(100, 114, 99, 112, rows)
    _ohlc(112, 118, 110, 116, rows)
    _ohlc(116, 130, 115, 124, rows)
    _ohlc(124, 126, 118, 120, rows)
    _ohlc(120, 122, 116, 117, rows)
    _ohlc(110, 114, 90, 108, rows)
    _ohlc(104, 105, 101, 102, rows)
    _ohlc(102, 120, 101.5, 118, rows)
    _ohlc(118, 150, 117, 148, rows)
    _ohlc(148, 149, 120, 122, rows)
    _ohlc(122, 123, 108, 110, rows)
    _ohlc(110, 111, 102, 103, rows)
    found = find_setups("TEST", rows, swing_len=2)
    longs = [s for s in found if s["side"] == "long"]
    assert longs, found
    setup = longs[0]
    assert setup["status"] == "ready"
    assert setup["rr_t1"] >= 1.2
    assert setup["counter_edge"] is False
    assert setup["pd_zone"] == "Discount"
    assert all(s["counter_edge"] for s in found if s["side"] == "short")


def test_double_bottom_is_a_pattern_hit():
    wave = [22, 21.5, 21, 20.5, 20, 19, 16, 13, 11, 12, 15, 18, 19, 16, 13, 11.2, 12, 16, 18.8, 19.1, 19.0]
    series = [{"t": f"d{i}", "o": c, "h": c + 0.4, "l": c - 0.3, "c": c} for i, c in enumerate(wave)]
    hits = scan_patterns("WAVE", series)
    assert any(h["pattern"] == "W / double bottom" and h["direction"] == "long" for h in hits)


def test_prior_session_is_prepended_as_15m_bars(tmp_path):
    live = tmp_path / "livefeed"
    (live / "live").mkdir(parents=True)
    earlier = []
    for minute in ("09:15", "09:30"):
        earlier.append(json.dumps({"m": minute, "s": {"AAA": [10, 11, 9, 10.5]}}))
    (live / "live" / "bars_1m_2026-12-07.jsonl").write_text("\n".join(earlier) + "\n")
    today = json.dumps({"m": "09:15", "s": {"AAA": [12, 13, 11, 12.5]}})
    (live / "live" / "bars_1m_2026-12-08.jsonl").write_text(today + "\n")
    payload = scan_session(live, tmp_path / "data", "2026-12-08", "15m", symbols=["AAA"])
    # The scan itself may find no setup on two bars. The history cache is the
    # proof that yesterday was resampled and kept for the next tick.
    cached = json.loads((tmp_path / "data" / "scan" / "history_15m.json").read_text())
    rows = cached["symbols"]["AAA"]
    assert rows[0]["t"].startswith("2026-12-07")
    assert rows[0]["o"] == 10 and rows[0]["c"] == 10.5
    assert payload["smc"]["tf"] == "15m"


def test_replay_session_writes_asof_and_tf(tmp_path):
    live = tmp_path / "livefeed"
    (live / "live").mkdir(parents=True)
    (live / "universe.json").write_text(json.dumps({"instruments": [{"symbol": "AAA"}]}))
    lines = []
    price = 100.0
    for i, minute in enumerate(["09:15", "09:16", "09:30", "09:45", "10:00"]):
        price += 0.4
        bar = [price - 0.2, price + 0.3, price - 0.4, price]
        lines.append(json.dumps({"m": minute, "s": {"AAA": bar}}))
    (live / "live" / "bars_1m_2026-12-08.jsonl").write_text("\n".join(lines) + "\n")
    payload = scan_session(live, tmp_path / "data", "2026-12-08", "15m", through="10:00", symbols=["AAA"])
    assert payload["smc"]["tf"] == "15m"
    assert payload["smc"]["asof"].startswith("2026-12-08T10:00")
    assert "setups" in payload["smc"]
    assert payload["patterns"]["tf"] == "15m"
    assert "hits" in payload["patterns"]
    write_scan(tmp_path / "data", "15m", payload)
    assert read_scan(tmp_path / "data", "smc", "15m")["tf"] == "15m"


def _long_shape():
    rows = []
    for _ in range(8):
        _ohlc(110, 112, 108, 110, rows)
    for bar in [(108, 109, 96, 100), (100, 114, 99, 112), (112, 118, 110, 116), (116, 130, 115, 124),
                (124, 126, 118, 120), (120, 122, 116, 117), (110, 114, 90, 108), (104, 105, 101, 102),
                (102, 120, 101.5, 118), (118, 150, 117, 148), (148, 149, 120, 122), (122, 123, 108, 110)]:
        _ohlc(*bar, rows)
    return rows


def test_price_still_above_the_zone_is_a_watch_setup_not_nothing():
    rows = _long_shape()
    _ohlc(120, 126, 119, 125, rows)  # pulled back, but not into the zone yet
    found = find_setups("TEST", rows, swing_len=2)
    watch = [s for s in found if s["side"] == "long" and s["status"] == "watch"]
    assert watch, found
    assert all(s["rr_t1"] >= 1.2 and 0 < s["dist_atr"] <= 4 for s in watch)
    assert all(s["sweep"] is True for s in watch)


def test_a_bearish_last_break_gives_no_long():
    rows = _long_shape()
    _ohlc(110, 111, 60, 62, rows)  # closes under the last swing low: structure turns bearish
    assert not [s for s in find_setups("TEST", rows, swing_len=2) if s["side"] == "long"]


def test_stage_counts_show_where_a_scan_dies():
    stats: dict = {}
    short = [{"t": str(i), "o": 10, "h": 11, "l": 9, "c": 10} for i in range(10)]
    assert find_setups("SHORT", short, swing_len=15, stats=stats) == []
    assert stats == {"symbols": 1}
    find_setups("TEST", _long_shape() + [{"t": "z", "o": 110, "h": 111, "l": 102, "c": 103}], swing_len=2, stats=stats)
    for stage in ("enough_bars", "swings", "long:trend", "long:sweep_then_break", "long:rr_ok"):
        assert stats[stage] == 1, stats


def test_history_merge_keeps_recorder_rows_and_drops_today():
    from liveboard.scan.history import merge_daily, merge_intraday, parse_chart

    long_rows = [{"t": f"2026-12-0{d}", "o": 1, "h": 2, "l": 0.5, "c": d} for d in (1, 2, 3)]
    rec = [{"t": "2026-12-03", "o": 9, "h": 9, "l": 9, "c": 9}, {"t": "2026-12-04", "o": 5, "h": 5, "l": 5, "c": 5}]
    merged = merge_daily(long_rows, rec, "2026-12-05")
    assert [r["t"] for r in merged] == ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    assert merged[2]["c"] == 9
    assert merge_daily(long_rows, [], "2026-12-03")[-1]["t"] == "2026-12-02"

    yahoo = [{"t": f"2026-12-0{d} 09:15", "o": 1, "h": 1, "l": 1, "c": 1} for d in (1, 2, 3, 4)]
    recorder = [{"t": "2026-12-03 09:15", "o": 7, "h": 7, "l": 7, "c": 7}]
    rows = merge_intraday(yahoo, recorder, "2026-12-04")
    assert [r["t"][:10] for r in rows] == ["2026-12-01", "2026-12-02", "2026-12-03"]
    assert rows[-1]["c"] == 7

    body = {"chart": {"result": [{
        "timestamp": [1796874300, 1796874300 + 3600 * 6 + 900],  # 09:15 IST and the 15:30 auction print
        "indicators": {"quote": [{"open": [1, 2], "high": [1, 2], "low": [1, 2], "close": [1, 2]}]},
    }]}}
    got = parse_chart(body, "15m")
    assert [r["t"][11:] for r in got] == ["09:15"]
