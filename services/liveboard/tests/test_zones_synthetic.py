"""Hand-built 5-minute sequences for each detector. Lookback is 1 so a swing
is just a bar strictly beyond both neighbours."""

from liveboard.zones.detect import analyze, evaluate_entry, nearest_zone
from liveboard.zones.service import ZoneCache, bars_5m

CFG = {
    "swing_lookback": 1,
    "displacement_mult": 1.5,
    "equal_tolerance_pct": 0.15,
    "fvg_min_mult": 0.2,
    "stop_buffer_mult": 0.1,
    "min_rr": 1.2,
}


def bar(t, o, h, l, c, fc=None):
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": 1, "fc": fc}


def t_at(i):
    # 09:15, 09:20, ... 
    start = 9 * 60 + 15 + i * 5
    return f"{start // 60:02d}:{start % 60:02d}"


def bars(rows):
    return [bar(t_at(i), *row) for i, row in enumerate(rows)]


def test_resample_buckets_from_1m():
    minutes = ["09:15", "09:16", "09:19", "09:20", "09:24"]
    o = [10, 10.5, 11, 12, 12.5]
    h = [10.2, 11, 11.2, 13, 12.8]
    l = [9.8, 10.4, 10.6, 11.5, 12.2]
    c = [10.1, 10.8, 11.1, 12.4, 12.6]
    v = [1, 1, 1, 2, 2]
    fc = [10, 10, 11, 12, 13]
    out = bars_5m(minutes, o, h, l, c, v, fc)
    assert [b["t"] for b in out] == ["09:15", "09:20"]
    assert out[0]["o"] == 10
    assert out[0]["h"] == 11.2
    assert out[0]["l"] == 9.8
    assert out[0]["c"] == 11.1
    assert out[0]["v"] == 3
    assert out[1]["fc"] == 13


def test_bullish_order_block_then_mitigation_and_invalidation():
    # Swing high at bar 1 (12). Down candle bar 3 is the OB. Bar 4 displaces
    # through 12. Bar 6 trades the 50% of the body. Bar 8 closes below the body.
    rows = [
        (10.0, 11.0, 9.5, 10.5),
        (10.5, 12.0, 10.2, 11.6),
        (11.6, 11.8, 10.4, 10.6),
        (10.6, 10.7, 9.0, 9.3),
        (9.3, 13.6, 9.2, 13.2),
        (13.2, 13.5, 12.4, 12.8),
        (12.8, 12.9, 9.7, 12.2),  # low through mid of body [9.3, 10.6] → mitigate
        (12.2, 12.4, 11.5, 11.8),
        (11.8, 11.9, 8.5, 8.8),  # close below 9.3 → invalidate
    ]
    det = analyze(bars(rows), config=CFG)
    bull = [e for e in det["structure"] if e["side"] == "bullish"]
    assert bull and bull[0]["kind"] == "BOS"
    assert bull[0]["level"] == 12.0
    obs = [z for z in det["order_blocks"] if z["side"] == "bullish"]
    assert len(obs) == 1
    ob = obs[0]
    assert ob["basis"] == "body"
    assert ob["t"] == t_at(3)
    assert ob["top"] == 10.6 and ob["bottom"] == 9.3
    assert ob["mitigated"] and ob["mitigated_at"] == t_at(6)
    assert ob["invalidated"] and ob["invalidated_at"] == t_at(8)


def test_bearish_ob_is_the_mirror():
    rows = [
        (10.0, 10.4, 9.0, 9.4),
        (9.4, 9.6, 8.0, 8.4),     # swing low 8.0
        (8.4, 9.5, 8.3, 9.3),
        (9.3, 11.2, 9.2, 11.0),   # up candle, OB
        (11.0, 11.1, 7.2, 7.4),   # close through 8.0
    ]
    det = analyze(bars(rows), config=CFG)
    bear = [e for e in det["structure"] if e["side"] == "bearish"]
    assert bear and bear[0]["kind"] == "BOS"
    obs = [z for z in det["order_blocks"] if z["side"] == "bearish"]
    assert len(obs) == 1
    # body of the up candle is 9.3–11.0 (not the wick at 11.2)
    assert obs[0]["bottom"] == 9.3
    assert obs[0]["top"] == 11.0
    assert obs[0]["basis"] == "body"


def test_choch_after_the_direction_flips():
    rows = [
        (10, 11, 9.6, 10.4),
        (10.4, 12, 10.2, 11.7),
        (11.7, 11.8, 10.5, 10.7),
        (10.7, 10.8, 9.2, 9.4),
        (9.4, 13.4, 9.3, 13.0),   # BOS up through 12
        (13.0, 13.2, 12.2, 12.4),
        (12.4, 12.5, 8.6, 8.8),   # close through the swing low → CHoCH down
    ]
    det = analyze(bars(rows), config=CFG)
    kinds = [(e["kind"], e["side"]) for e in det["structure"]]
    assert ("BOS", "bullish") in kinds
    assert ("CHoCH", "bearish") in kinds


def test_fvg_fill():
    rows = [
        (10, 10.4, 9.6, 10.2),          # high 10.4
        (10.2, 11.0, 10.1, 10.8),
        (11.5, 12.2, 11.4, 12.0),        # low 11.4 > 10.4 → bullish FVG
        (12.0, 12.2, 10.9, 11.8),        # still above 10.4, and not a new gap over bar 1
        (11.8, 11.9, 10.0, 10.5),        # low through 10.4 → filled
    ]
    det = analyze(bars(rows), config=CFG)
    gaps = [g for g in det["fvgs"] if g["side"] == "bullish"]
    assert len(gaps) == 1
    assert gaps[0]["bottom"] == 10.4 and gaps[0]["top"] == 11.4
    assert gaps[0]["filled"] and gaps[0]["filled_at"] == t_at(4)

    unfilled = analyze(bars(rows[:4]), config=CFG)
    assert unfilled["fvgs"] and unfilled["fvgs"][0]["filled"] is False


def test_equal_highs_and_sweep_rules():
    # Two swing highs 0.10% apart, then a wick through that closes back,
    # and a separate close-through that must not count as a sweep.
    # 100 vs 100.10 is 0.10% < 0.15%.
    rows = [
        (99.0, 99.4, 98.6, 99.2),
        (99.2, 100.00, 99.0, 99.4),   # swing high 100
        (99.4, 99.6, 98.8, 99.0),
        (99.0, 99.5, 98.7, 99.3),
        (99.3, 100.10, 99.1, 99.5),   # swing high 100.10
        (99.5, 99.7, 98.9, 99.2),
        (99.2, 100.40, 99.0, 99.6),   # wick above ~100.05, close back under
    ]
    det = analyze(bars(rows), config=CFG)
    eqs = [lv for lv in det["liquidity"] if lv["kind"] == "equal_highs"]
    assert eqs, det["swing_highs"]
    assert eqs[0]["count"] == 2
    assert eqs[0]["swept"] is True
    assert eqs[0]["swept_at"] == t_at(6)

    # Close beyond the level is a break, not a sweep.
    rows[-1] = (99.2, 100.80, 99.4, 100.70)
    det2 = analyze(bars(rows), config=CFG)
    eqs2 = [lv for lv in det2["liquidity"] if lv["kind"] == "equal_highs"]
    assert eqs2 and eqs2[0]["swept"] is False


def test_previous_day_and_opening_range():
    rows = [
        (10, 11, 9.5, 10.4),   # 09:15
        (10.4, 10.8, 10.0, 10.2),
        (10.2, 10.6, 9.8, 10.1),  # 09:25, OR ends
        (10.1, 12.2, 10.0, 10.3),  # wick through PDH 12 and ORH, close back
        (10.3, 10.5, 8.4, 10.0),   # wick through PDL 9 and ORL, close back
    ]
    det = analyze(bars(rows), prev={"high": 12.0, "low": 9.0, "close": 10.0}, config=CFG)
    by_kind = {lv["kind"]: lv for lv in det["liquidity"]}
    assert by_kind["pdh"]["swept"] and by_kind["pdl"]["swept"]
    assert by_kind["orh"]["price"] == 11
    assert by_kind["orl"]["price"] == 9.5
    assert by_kind["orh"]["swept"] and by_kind["orl"]["swept"]


def test_pullback_flag_respects_rr_and_discount():
    # Build a bullish CHoCH/BOS off a swept low, leave price in the upper
    # half of the OB, and park an unswept high far enough for R:R >= 1.2.
    rows = [
        (20, 21, 19.4, 20.4),
        (20.4, 22.0, 20.2, 21.4),     # swing high 22, later the target
        (21.4, 21.5, 19.6, 19.8),
        (19.8, 20.0, 18.0, 19.6),     # swing low 18
        (19.6, 19.7, 17.4, 19.2),     # wick under 18, close back → sweep, and a down body
        (19.2, 24.5, 19.1, 24.0),     # BOS through 22
        (24.0, 24.2, 23.2, 23.6),
        (20.2, 20.4, 19.9, 20.05),    # back into the OB body, above its midpoint
    ]
    # The OB should be the last down candle before the break (bar 4, body 17.4-19.6? 
    # open 19.6 close 19.2, low 17.4). Upper half is mid..top.
    det = analyze(bars(rows), config=CFG)
    obs = [z for z in det["order_blocks"] if z["side"] == "bullish" and not z["mitigated"]]
    assert obs, [(z["t"], z["top"], z["bottom"], z["mitigated"]) for z in det["order_blocks"]]
    ob = obs[-1]
    price = (ob["mid"] + ob["top"]) / 2
    # Plant the last close at that price so the flag sees price inside the zone.
    rows[-1] = (price, ob["top"], ob["mid"] + 0.01, price)
    det = analyze(bars(rows), config=CFG)
    plan = evaluate_entry(det, "bullish", price)
    assert plan is not None, (det["structure"], det["order_blocks"], det["dealing_range"])
    assert plan["flag"] == "pullback into zone"
    assert plan["rr"] >= 1.2
    assert plan["entry"] == plan["zone_top"]
    assert plan["stop"] < plan["zone_bottom"]
    assert plan["target"] > plan["entry"]

    # Same geometry with the target too close fails the 1.2 filter.
    tight = dict(CFG, min_rr=50)
    assert evaluate_entry(det, "bullish", price, tight) is None
    # A bearish board does not inherit the bullish flag.
    assert evaluate_entry(det, "bearish", price) is None
    # No side, no flag (symbol not on the top-20 board).
    assert evaluate_entry(det, None, price) is None


def test_nearest_zone_is_zero_inside_an_active_zone():
    rows = [
        (10, 10.4, 9.6, 10.2),
        (10.2, 11.0, 10.1, 10.8),
        (11.6, 12.2, 11.5, 12.0),
    ]
    det = analyze(bars(rows), config=CFG)
    gap = det["fvgs"][0]
    inside = (gap["top"] + gap["bottom"]) / 2
    nz = nearest_zone(det, inside)
    assert nz["kind"] == "fvg" and nz["distance_pct"] == 0


def test_cache_recomputes_only_when_the_minute_changes():
    cache = ZoneCache()
    calls = {"n": 0}

    def build():
        calls["n"] += 1
        return {"v": calls["n"]}

    assert cache.get("2026-12-04", "ABC", ("10:00", 10), build)["v"] == 1
    assert cache.get("2026-12-04", "ABC", ("10:00", 10), build)["v"] == 1
    assert calls["n"] == 1
    assert cache.get("2026-12-04", "ABC", ("10:01", 11), build)["v"] == 2
    assert cache.hits == 1 and cache.misses == 2
