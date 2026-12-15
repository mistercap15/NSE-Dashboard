"""Edge report: path stats, aggregates, and a 12:00 shadow that does not change 11:30."""

import json

from liveboard.app import app
from liveboard.edge import (
    RECOMPUTED_SESSIONS,
    aggregate,
    build_edge,
    fill_path,
    in_shadow_window,
)
from liveboard.papertest import save_paper
from liveboard.zones.actions import ENTRY_DEADLINE, LAST_ENTRY_LABEL, advance_idea


def _empty_det(candles):
    return {"candles": candles, "order_blocks": [], "fvgs": [], "liquidity": [
        {"kind": "swing_high", "side": "buy", "price": 110.0, "swept": False, "t": "09:30"},
    ], "structure": []}


def _sig():
    return {
        "symbol": "AAA", "side": "bullish", "status": "waiting_fill", "phase": "watch",
        "time": "10:55", "shown_at": "11:00",
        "zone": {"top": 102.0, "bottom": 100.0, "kind": "fvg", "t": "09:40"},
        "entry": 102.0, "stop": 101.0, "target": 110.0, "rr": 2.0, "touched": False,
        "entry_label": None, "entry_time": None, "fill_time": None, "confirm_time": None,
        "away_since": None, "adr": 10.0, "grade": "B", "reason": None, "result": None, "r": None,
    }


def test_live_cutoff_is_unchanged_and_shadow_cutoff_can_fill_at_1130():
    assert ENTRY_DEADLINE == "11:30"
    assert LAST_ENTRY_LABEL == "11:25"
    live = _sig()
    candle = {"t": "11:25", "o": 103, "h": 104, "l": 101, "c": 104}
    advance_idea(live, candle, {"t": "11:30", "o": 104.1, "h": 104.2, "l": 103.5, "c": 104}, _empty_det([]), [], 10.0)
    assert live["status"] == "expired"
    assert live["reason"] == "Past entry window"
    assert live.get("fill_time") is None

    shadow = _sig()
    prior = [{"t": "11:20", "o": 103, "h": 104, "l": 101, "c": 103}]
    nxt = {"t": "11:30", "o": 104.1, "h": 104.4, "l": 103.8, "c": 104.0}
    advance_idea(shadow, candle, nxt, _empty_det(prior), prior, 10.0, entry_deadline="12:00")
    assert shadow["status"] == "filled"
    assert shadow["entry_time"] == "11:30"
    assert shadow["entry"] == 104.1
    assert in_shadow_window("11:30") and in_shadow_window("11:55")
    assert not in_shadow_window("11:25") and not in_shadow_window("12:00")
    assert ENTRY_DEADLINE == "11:30"


def test_fill_path_horizons_mfe_mae_and_who_was_hit_first():
    bars = [
        {"t": "10:00", "o": 100, "h": 101, "l": 99.5, "c": 100.5},
        {"t": "10:05", "o": 100.5, "h": 101.2, "l": 100.2, "c": 101},
        {"t": "10:15", "o": 101, "h": 102.2, "l": 100.8, "c": 102},
        {"t": "10:30", "o": 102, "h": 103.2, "l": 101.5, "c": 103},
        {"t": "10:40", "o": 103, "h": 104.5, "l": 102.8, "c": 104.2},
        {"t": "11:00", "o": 104, "h": 104.1, "l": 102.5, "c": 103},
    ]
    fill = {"side": "long", "entry": 100.0, "stop": 98.0, "target": 104.0, "entry_time": "10:00"}
    path = fill_path(fill, bars)
    assert path["path"] is True
    assert path["chg_5_pct"] == 1.0
    assert path["chg_15_pct"] == 2.0
    assert path["chg_30_pct"] == 3.0
    assert path["chg_60_pct"] == 3.0
    assert path["chg_close_pct"] == 3.0
    assert path["edge_5_pct"] == 1.0
    assert path["mfe_pct"] == 4.5
    assert path["mae_pct"] == 0.5
    assert path["mfe_r"] == 2.25
    assert path["mae_r"] == 0.25
    assert path["first_hit"] == "target"

    stop_bars = [
        {"t": "10:00", "o": 100, "h": 100.4, "l": 97.5, "c": 98.5},
    ]
    assert fill_path(fill, stop_bars)["first_hit"] == "stop"
    both = [{"t": "10:00", "o": 100, "h": 104.5, "l": 97.0, "c": 101}]
    assert fill_path(fill, both)["first_hit"] == "stop"
    through = [{"t": "10:00", "o": 100, "h": 105, "l": 97.0, "c": 104.2}]
    assert fill_path(fill, through)["first_hit"] == "target"

    short = fill_path(
        {"side": "short", "entry": 100.0, "stop": 102.0, "target": 96.0, "entry_time": "10:00"},
        [{"t": "10:00", "o": 100, "h": 100.5, "l": 99, "c": 99.5}, {"t": "10:05", "o": 99.5, "h": 99.6, "l": 98, "c": 98}],
    )
    assert short["chg_5_pct"] == -2.0
    assert short["edge_5_pct"] == 2.0
    assert short["mfe_pct"] == 2.0
    assert short["mae_pct"] == 0.5


def test_aggregates_by_grade_side_and_quality_tags():
    rows = [
        {
            "grade": "A", "side": "long", "sector": "Pharma", "entry_time": "10:10",
            "quality": {"age": "fresh", "vwap_side": "above", "touched_before": False, "width_atr": 0.8, "impulse": 2.0, "time_bucket": "morning"},
            "path": True, "chg_5_pct": 1.0, "chg_15_pct": None, "chg_30_pct": None, "chg_60_pct": None, "chg_close_pct": 1.0,
            "edge_5_pct": 1.0, "edge_15_pct": None, "edge_30_pct": None, "edge_60_pct": None, "edge_close_pct": 1.0,
            "mfe_r": 1.5, "mae_r": 0.2, "mfe_pct": 1.0, "mae_pct": 0.2, "first_hit": "target",
        },
        {
            "grade": "B", "side": "short", "sector": "Banking", "entry_time": "14:40",
            "quality": {"age": "old", "vwap_side": "below", "touched_before": True, "width_atr": 3.0, "impulse": 6.0, "time_bucket": "late"},
            "path": True, "chg_5_pct": -1.0, "chg_15_pct": None, "chg_30_pct": None, "chg_60_pct": None, "chg_close_pct": -1.0,
            "edge_5_pct": 1.0, "edge_15_pct": None, "edge_30_pct": None, "edge_60_pct": None, "edge_close_pct": 1.0,
            "mfe_r": 0.4, "mae_r": 1.0, "mfe_pct": 0.4, "mae_pct": 1.0, "first_hit": "stop",
        },
    ]
    grouped = aggregate(rows)
    assert grouped["summary"]["n"] == 2
    assert grouped["summary"]["target_first"] == 1 and grouped["summary"]["stop_first"] == 1
    assert grouped["by_grade"]["A"]["n"] == 1
    assert grouped["by_side"]["short"]["avg_edge_5_pct"] == 1.0
    assert grouped["by_time"]["morning"]["n"] == 1 and grouped["by_time"]["late"]["n"] == 1
    assert grouped["by_sector"]["Pharma"]["n"] == 1
    assert grouped["by_age"]["fresh"]["n"] == 1 and grouped["by_age"]["old"]["n"] == 1
    assert grouped["by_vwap_side"]["above"]["n"] == 1
    assert grouped["by_touched_before"]["untouched"]["n"] == 1
    assert grouped["by_width"]["mid"]["n"] == 1 and grouped["by_width"]["wide"]["n"] == 1
    assert grouped["by_impulse"]["small"]["n"] == 1 and grouped["by_impulse"]["large"]["n"] == 1


def _minute(t, o, h, l, c):
    return json.dumps({"m": t, "s": {"AAA": [o, h, l, c, 10, None, None]}})


def test_edge_report_is_read_only_and_labels_december_7_and_8(tmp_path, monkeypatch):
    ideas = [{
        "symbol": "AAA", "side": "long", "grade": "A", "shown_at": "10:00",
        "entry_time": "10:00", "entry": 100.0, "stop": 98.0, "target": 104.0,
        "result": "W", "r": 2.0, "filled": True, "fill_time": "10:00", "status": "win",
        "quality": {
            "age": "fresh", "bars_since": 1, "touched_before": False,
            "width_atr": 0.8, "width_pct": 0.2, "impulse": 2.0,
            "vwap_side": "above", "time_bucket": "morning",
        },
    }]
    save_paper(tmp_path, "2026-12-09", ideas, "15:15", backfilled=False)
    save_paper(tmp_path, "2026-12-07", ideas, "15:15", backfilled=False)
    kept = (tmp_path / "papertest" / "2026-12-07.json").read_bytes()
    kept_9 = (tmp_path / "papertest" / "2026-12-09.json").read_bytes()
    lines = [
        _minute("10:00", 100, 101, 99.5, 100.5),
        _minute("10:05", 100.5, 101.2, 100.2, 101),
        _minute("10:15", 101, 102.2, 100.8, 102),
        _minute("10:40", 103, 104.5, 102.8, 104.2),
    ]
    live = tmp_path / "live"
    live.mkdir()
    (live / "bars_1m_2026-12-09.jsonl").write_text("\n".join(lines) + "\n")
    (live / "bars_1m_2026-12-08.jsonl").write_text("\n".join(lines) + "\n")

    def walk(book, session, config=None, through=None, entry_deadline=None):
        if entry_deadline == "12:00":
            return ([{
                "symbol": "AAA", "side": "bullish", "grade": "B",
                "fill_time": "11:35", "entry_time": "11:35", "shown_at": "11:30",
                "entry": 100.0, "stop": 98.0, "target": 104.0,
                "result": "W", "r": 1.5, "status": "win",
                "quality": {"age": "old", "vwap_side": "below", "touched_before": True, "width_atr": 2.0, "impulse": 5.5, "time_bucket": "midday"},
            }], [])
        if session == "2026-12-08":
            return ([{
                "symbol": "AAA", "side": "bullish", "grade": "A",
                "fill_time": "10:00", "entry_time": "10:00",
                "entry": 100.0, "stop": 98.0, "target": 104.0,
                "result": "W", "r": 2.0, "status": "win",
                "quality": {"age": "fresh", "time_bucket": "morning", "vwap_side": "above", "touched_before": False, "width_atr": 0.8, "impulse": 2.0},
            }], [])
        return ([], [])

    monkeypatch.setattr("liveboard.zones.actions.walk_session", walk)
    report = build_edge(tmp_path, tmp_path, sectors={"AAA": "Pharma"})
    assert (tmp_path / "papertest" / "2026-12-07.json").read_bytes() == kept
    assert (tmp_path / "papertest" / "2026-12-09.json").read_bytes() == kept_9
    assert not (tmp_path / "signals").exists() or not any((tmp_path / "signals").glob("*.json"))

    by_day = {row["session"]: row for row in report["sessions"]}
    assert by_day["2026-12-07"]["provenance"] == "recomputed"
    assert by_day["2026-12-09"]["provenance"] == "stored"
    assert "2026-12-08" in by_day and by_day["2026-12-08"]["provenance"] == "recomputed"
    assert set(RECOMPUTED_SESSIONS) == {"2026-12-07", "2026-12-08"}
    dec9 = by_day["2026-12-09"]
    assert dec9["n_fills"] == 1
    assert dec9["fills"][0]["chg_5_pct"] == 1.0
    assert dec9["fills"][0]["first_hit"] == "target"
    assert dec9["fills"][0]["sector"] == "Pharma"
    assert dec9["shadow"]["n_fills"] == 1
    assert dec9["shadow"]["fills"][0]["entry_time"] == "11:35"
    assert report["summary"]["n"] == dec9["n_fills"] + by_day["2026-12-07"]["n_fills"] + by_day["2026-12-08"]["n_fills"]
    assert all(row["entry_time"] < "11:30" or row["entry_time"] >= "12:00" for row in report["sessions"] for row in row["fills"])
    assert report["shadow"]["summary"]["n"] == 2
    assert report["live_entry_cutoff"] == "11:30"
    assert report["shadow_entry_cutoff"] == "12:00"
    assert report["read_only"] is True
    paths = [getattr(r, "path", None) for r in app.routes]
    assert "/api/edge" in paths
