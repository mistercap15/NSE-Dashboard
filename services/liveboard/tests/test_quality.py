"""Zone quality tags are descriptive. They do not change a trade decision."""

from liveboard.zones.actions import ENTRY_DEADLINE
from liveboard.zones.detect import analyze
from liveboard.zones.quality import public_quality, time_bucket, zone_quality
from liveboard.zones.service import _public


def _bar(t, o, h, l, c, v=10):
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}


def _zone(t="09:20", top=102.0, bottom=100.0, impulse=2.2):
    return {"t": t, "formed_t": t, "top": top, "bottom": bottom, "impulse": impulse}


def test_fresh_until_three_bars_and_old_after_a_touch_or_a_fourth_bar():
    candles = [
        _bar("09:20", 100, 102, 99, 101, v=10),
        _bar("09:25", 103, 104, 102.5, 103.5, v=10),
        _bar("09:30", 103.5, 105, 103, 104, v=10),
        _bar("09:35", 104, 106, 103.5, 105, v=10),
    ]
    zone = _zone()
    fresh = zone_quality(zone, candles, avg_range=2.0, price=103.5, asof_bar="09:35", clock="09:40")
    assert fresh["age"] == "fresh"
    assert fresh["bars_since"] == 3
    assert fresh["touched_before"] is False
    assert fresh["width_atr"] == 1.0
    assert fresh["width_pct"] == (2.0 / 103.5) * 100
    assert fresh["impulse"] == 2.2
    assert fresh["time_bucket"] == "open"
    older = candles + [_bar("09:40", 105, 107, 104.5, 106, v=10)]
    assert zone_quality(zone, older, 2.0, 104, "09:40")["age"] == "old"
    touched = [
        _bar("09:20", 100, 102, 99, 101, v=10),
        _bar("09:25", 101, 102.2, 100.2, 101.5, v=10),  # trades 100.2-102.2 into the band
        _bar("09:30", 101.5, 104, 101.4, 103, v=10),
    ]
    tagged = zone_quality(zone, touched, 2.0, 103, "09:30", clock="09:35")
    assert tagged["touched_before"] is True
    assert tagged["age"] == "old"
    assert tagged["bars_since"] == 2


def test_vwap_side_uses_five_minute_volume():
    # Two bars: typical 100 and 130, equal volume, VWAP 115. Price 120 is above.
    candles = [
        _bar("10:00", 99, 101, 99, 100, v=10),
        _bar("10:05", 129, 131, 129, 130, v=10),
    ]
    q = zone_quality(_zone("10:00"), candles, 2.0, 120, "10:05", clock="10:10")
    assert q["vwap"] == 115
    assert q["vwap_side"] == "above"
    assert q["time_bucket"] == "morning"
    below = zone_quality(_zone("10:00"), candles, 2.0, 110, "10:05", clock="10:10")
    assert below["vwap_side"] == "below"
    assert zone_quality(_zone("10:00"), [_bar("10:00", 1, 1, 1, 1, v=0)], 1, 1, "10:00")["vwap_side"] is None


def test_time_buckets():
    assert time_bucket("09:20") == "open"
    assert time_bucket("10:00") == "morning"
    assert time_bucket("11:29") == "morning"
    assert time_bucket("11:30") == "midday"
    assert time_bucket("14:29") == "midday"
    assert time_bucket("14:30") == "late"


def test_detector_publishes_impulse_and_quality_without_changing_the_rule():
    cfg = {
        "swing_lookback": 1,
        "displacement_mult": 1.5,
        "equal_tolerance_pct": 0.15,
        "fvg_min_mult": 0.2,
        "stop_buffer_mult": 0.1,
        "min_rr": 1.2,
    }

    def t_at(i):
        start = 9 * 60 + 15 + i * 5
        return f"{start // 60:02d}:{start % 60:02d}"

    def bars(rows):
        return [{"t": t_at(i), "o": o, "h": h, "l": l, "c": c, "v": 1} for i, (o, h, l, c) in enumerate(rows)]

    rows = [
        (10.0, 11.0, 9.5, 10.5),
        (10.5, 12.0, 10.2, 11.6),
        (11.6, 11.8, 10.4, 10.6),
        (10.6, 10.7, 9.0, 9.3),
        (9.3, 13.6, 9.2, 13.2),
        (13.2, 13.5, 12.4, 12.8),
        (12.8, 12.9, 11.5, 12.2),
        (12.2, 12.4, 11.5, 11.8),
    ]
    det = analyze(bars(rows), config=cfg)
    ob = [z for z in det["order_blocks"] if z["side"] == "bullish"][0]
    assert ob["impulse"] is not None and ob["impulse"] >= 1.5
    assert ob["formed_t"] == ob["break_t"]
    pub = _public(det, {}, det["candles"][-1]["c"], "bullish", adr=10)
    quality = pub["order_blocks"][0]["quality"]
    assert public_quality(quality)["age"] in ("fresh", "old")
    for key in ("age", "bars_since", "touched_before", "width_atr", "width_pct", "impulse", "vwap_side", "time_bucket"):
        assert key in quality
    assert quality["impulse"] >= 1.5
    assert quality["width_atr"] > 0 and quality["width_pct"] > 0
    assert ENTRY_DEADLINE == "11:30"
