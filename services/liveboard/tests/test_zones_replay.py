"""Friday 4 Dec 2026 candles.

tests/fixtures/replay_2026-12-04_sample.json is POLYCAB, SIEMENS and PETRONET
cut from the real replay (the full file is gitignored at ~3.8 MB). The board
integration check runs only when that full replay is on disk.
"""

from pathlib import Path

import pytest

from liveboard.app import app
from liveboard.sources import ReplaySource
from liveboard.zones.detect import analyze, evaluate_entry
from liveboard.zones.service import ZoneCache, bars_5m, load_1m, zone_board, zone_symbol

FIXTURE = Path(__file__).parent / "fixtures" / "replay_2026-12-04_sample.json"
FULL = Path(__file__).resolve().parents[1] / "data" / "replay" / "2026-12-04" / "replay.json"
SECTORS = {}


def _bars(src, sym, t):
    loaded = load_1m(src, sym, t)
    assert loaded is not None
    vol = [x or 0 for x in loaded["v"]]
    return bars_5m(loaded["minutes"], loaded["o"], loaded["h"], loaded["l"], loaded["c"], vol, loaded["fc"])


@pytest.fixture(scope="module")
def sample():
    if not FIXTURE.exists():
        pytest.skip("friday sample fixture missing")
    return ReplaySource(FIXTURE)


def test_routes_are_registered():
    paths = [getattr(r, "path", None) for r in app.routes]
    assert paths.index("/api/zones/board") < paths.index("/api/zones/{sym}")


def test_friday_zones_stay_inside_the_day(sample):
    for sym in ("POLYCAB", "SIEMENS", "PETRONET"):
        bars = _bars(sample, sym, "15:29")
        assert len(bars) == 75  # 09:15..15:25
        det = analyze(bars, {})
        hi = max(c["h"] for c in bars)
        lo = min(c["l"] for c in bars)
        assert det["order_blocks"] or det["fvgs"]
        for z in det["order_blocks"] + det["fvgs"]:
            assert lo <= z["bottom"] < z["top"] <= hi
            assert z["basis"] == "body" if "basis" in z else True
        for e in det["structure"]:
            assert e["kind"] in ("BOS", "CHoCH")
            assert e["t"] in {c["t"] for c in bars}
        for lv in det["liquidity"]:
            assert lv["kind"] in {
                "swing_high", "swing_low", "equal_highs", "equal_lows", "pdh", "pdl", "orh", "orl",
            }


def test_polycab_order_block_entry_on_friday(sample):
    bars = _bars(sample, "POLYCAB", "15:05")
    det = analyze(bars, {})
    plan = evaluate_entry(det, "bearish", bars[-1]["c"])
    assert plan is not None
    assert plan["flag"] == "pullback into zone"
    assert plan["zone_kind"] == "order_block"
    assert plan["structure_kind"] == "BOS"
    assert plan["rr"] >= 1.2
    assert plan["target"] < plan["entry"] < plan["stop"]


def test_siemens_fvg_entry_on_friday(sample):
    bars = _bars(sample, "SIEMENS", "13:50")
    det = analyze(bars, {})
    plan = evaluate_entry(det, "bearish", bars[-1]["c"])
    assert plan is not None
    assert plan["zone_kind"] == "fvg"
    assert plan["structure_kind"] == "CHoCH"
    assert plan["rr"] >= 1.2


def test_petronet_uptrend_prints_bullish_breaks(sample):
    bars = _bars(sample, "PETRONET", "15:29")
    det = analyze(bars, {})
    bull = [e for e in det["structure"] if e["side"] == "bullish" and e["kind"] == "BOS"]
    assert len(bull) >= 2
    assert any(z["side"] == "bullish" for z in det["order_blocks"])


def test_symbol_payload_and_unknown(sample):
    pub = zone_symbol(sample, "replay", sample.session, "petronet", "15:29", SECTORS, {}, ZoneCache())
    assert pub["symbol"] == "PETRONET"
    assert pub["tf"] == "5m"
    assert pub["ob_basis"] == "body"
    assert pub["session"] == "2026-12-04"
    assert pub["replay_time"] == "15:29"
    assert len(pub["candles_5m"]) == 75
    assert zone_symbol(sample, "replay", sample.session, "NOSUCH", "15:29", SECTORS, {}, ZoneCache()) is None


def test_render_friday_charts(sample):
    pytest.importorskip("matplotlib")
    from liveboard.zones.chart import render_payload

    out = Path("/opt/cursor/artifacts/liveboard-zones")
    if not out.parent.exists():
        out = Path(__file__).parent / "artifacts"
    specs = (("POLYCAB", "15:05"), ("SIEMENS", "13:50"), ("PETRONET", "15:29"))
    for sym, t in specs:
        bars = _bars(sample, sym, t)
        det = analyze(bars, {})
        # Draw the same payload shape the API returns, with the board side
        # forced so the entry annotation is visible on the two flagged names.
        side = "bearish" if sym != "PETRONET" else "bullish"
        pub = zone_symbol(sample, "replay", sample.session, sym, t, SECTORS, {}, ZoneCache())
        plan = evaluate_entry(det, side, bars[-1]["c"])
        if plan and side == "bearish":
            pub = dict(pub)
            pub["entry_flag"] = True
            pub["entry"] = {
                "flag": plan["flag"], "side": side, "zone_kind": plan["zone_kind"],
                "entry": round(plan["entry"], 2), "stop": round(plan["stop"], 2),
                "target": round(plan["target"], 2), "rr": round(plan["rr"], 2),
            }
        path = render_payload(pub, out / f"2026-12-04-{sym}-{t.replace(':', '')}.png")
        assert path.stat().st_size > 8000


@pytest.mark.skipif(not FULL.exists(), reason="full Friday replay is gitignored")
def test_full_board_flags_and_stays_fast():
    import time
    src = ReplaySource(FULL)
    cache = ZoneCache()
    t0 = time.perf_counter()
    board = zone_board(src, "replay", src.session, "15:05", SECTORS, {}, cache)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.5
    assert board["counts"]["bullish"] == 20
    assert board["counts"]["bearish"] == 20
    polycab = next(r for r in board["symbols"] if r["symbol"] == "POLYCAB")
    assert polycab["side"] == "bearish" and polycab["entry_flag"] is True
    # unchanged minute is a cache hit
    misses = cache.misses
    zone_board(src, "replay", src.session, "15:05", SECTORS, {}, cache)
    assert cache.hits >= 40
    assert cache.misses == misses
