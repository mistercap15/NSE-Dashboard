"""Previous-day OHLC: recorder file, adr.json for that date, then session bars."""

import importlib.util
import json
from datetime import date
from pathlib import Path

from liveboard.zones.detect import analyze
from liveboard.zones.prevday import NSE_HOLIDAYS_2026, load_prev_book, ohlc_from_jsonl, previous_trading_day
from liveboard.zones.service import resolve_prev

FEED = Path(__file__).resolve().parents[2] / "livefeed" / "prev_ohlc.py"


def _feed():
    spec = importlib.util.spec_from_file_location("livefeed_prev_ohlc", FEED)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_holiday_lists_match():
    assert _feed().NSE_HOLIDAYS_2026 == NSE_HOLIDAYS_2026
    # Friday 4 Dec 2026 -> Thursday 3 Dec. Monday 7 Dec -> Friday 4 Dec.
    assert previous_trading_day(date(2026, 12, 4)).isoformat() == "2026-12-03"
    assert previous_trading_day(date(2026, 12, 7)).isoformat() == "2026-12-04"
    assert previous_trading_day(date(2026, 12, 28)).isoformat() == "2026-12-24"  # 25 Dec holiday, 26-27 weekend


def test_writer_keeps_only_the_previous_trading_day(tmp_path):
    feed = _feed()
    cache = tmp_path / "cache" / "daily"
    cache.mkdir(parents=True)
    (cache / "POLYCAB_eq.json").write_text(json.dumps([
        {"date": "2026-12-02", "open": 1, "high": 2, "low": 0.5, "close": 1.5},
        {"date": "2026-12-03", "open": 10, "high": 12, "low": 9, "close": 11},
    ]))
    (cache / "OLD_eq.json").write_text(json.dumps([
        {"date": "2026-12-02", "open": 1, "high": 2, "low": 0.5, "close": 1.5},
    ]))
    payload = feed.build_payload(tmp_path, date(2026, 12, 4))
    assert payload["date"] == "2026-12-03"
    assert payload["for_session"] == "2026-12-04"
    assert set(payload["symbols"]) == {"POLYCAB"}
    assert payload["symbols"]["POLYCAB"]["h"] == 12
    path = tmp_path / "prev_ohlc.json"
    feed.write_prev_ohlc(path, payload)
    raw = json.loads(path.read_text())
    assert raw["n"] == 1 and "token" not in path.read_text().lower()


def test_adr_row_is_used_when_its_date_matches_and_close_differs():
    # The old 0.2% close check dropped this. The daily bar is the OHLC.
    adr = {"adr": {"POLYCAB": {
        "to": "2026-12-03", "last_open": 10, "last_high": 12, "last_low": 9, "last_close": 11,
    }}}
    prev = resolve_prev(11.5, adr, "POLYCAB", session="2026-12-04")
    assert prev["date"] == "2026-12-03"
    assert prev["high"] == 12 and prev["low"] == 9 and prev["open"] == 10
    assert prev["close"] == 11
    # A bar from the wrong day is not previous-day liquidity.
    adr["adr"]["POLYCAB"]["to"] = "2026-12-02"
    stale = resolve_prev(11.5, adr, "POLYCAB", session="2026-12-04")
    assert stale["high"] is None and stale["close"] == 11.5


def test_book_prefers_file_then_bars_and_feeds_pdh(tmp_path):
    from liveboard.zones import prevday
    prevday._memo["key"] = None

    (tmp_path / "prev_ohlc.json").write_text(json.dumps({
        "for_session": "2026-12-01",
        "date": "2026-11-30",
        "source": "upstox_daily",
        "symbols": {"POLYCAB": {"o": 1, "h": 99, "l": 1, "c": 50}},
    }))
    live = tmp_path / "live"
    live.mkdir()
    # Previous trading day of 2026-12-04 is 2026-12-03. Two minutes of bars.
    (live / "bars_1m_2026-12-03.jsonl").write_text(
        '{"m":"09:15","s":{"POLYCAB":[10,11,9,10.5,1,null,null]}}\n'
        '{"m":"15:29","s":{"POLYCAB":[14,16,13,15,2,null,null]}}\n'
    )
    book = load_prev_book(tmp_path, "2026-12-04")
    assert "POLYCAB" in book["symbols"]
    assert book["symbols"]["POLYCAB"]["source"] == "session_bars"
    assert book["symbols"]["POLYCAB"]["open"] == 10
    assert book["symbols"]["POLYCAB"]["high"] == 16
    assert book["symbols"]["POLYCAB"]["low"] == 9
    assert book["symbols"]["POLYCAB"]["close"] == 15

    # A file for this session wins over the bars.
    (tmp_path / "prev_ohlc.json").write_text(json.dumps({
        "for_session": "2026-12-04",
        "date": "2026-12-03",
        "source": "upstox_daily",
        "symbols": {"POLYCAB": {"o": 100, "h": 120, "l": 90, "c": 110}},
    }))
    prevday._memo["key"] = None
    book = load_prev_book(tmp_path, "2026-12-04")
    assert book["symbols"]["POLYCAB"]["high"] == 120
    assert book["symbols"]["POLYCAB"]["source"] == "upstox_daily"

    prev = resolve_prev(999, {}, "POLYCAB", book=book, session="2026-12-04")
    candles = [
        {"t": "09:15", "o": 100, "h": 101, "l": 99, "c": 100},
        {"t": "09:20", "o": 100, "h": 130, "l": 100, "c": 110},  # wick through 120, close back
        {"t": "09:25", "o": 110, "h": 112, "l": 108, "c": 109},
    ]
    det = analyze(candles, prev, config={"swing_lookback": 1, "displacement_mult": 99, "fvg_min_mult": 99, "min_zone_mult": 99})
    pdh = next(lv for lv in det["liquidity"] if lv["kind"] == "pdh")
    assert pdh["price"] == 120 and pdh["swept"] is True


def test_fetch_rows_keep_only_the_asof_day_and_skip_requires_both_files():
    feed = _feed()
    bars = {
        "POLYCAB": [
            {"date": "2026-12-02", "open": 7570, "high": 7598, "low": 7456, "close": 7545},
            {"date": "2026-12-03", "open": 7510, "high": 7530, "low": 7400, "close": 7513},
        ],
        "STALE": [{"date": "2026-12-02", "open": 1, "high": 2, "low": 0.5, "close": 1.5}],
    }
    got = feed.symbols_for_day(bars, "2026-12-03")
    assert set(got) == {"POLYCAB"}
    assert got["POLYCAB"]["c"] == 7513 and got["POLYCAB"]["h"] == 7530
    assert feed.baseline_is_current("2026-12-03", "2026-12-03", {"date": "2026-12-03", "n": 0}) is False
    assert feed.baseline_is_current("2026-12-03", "2026-12-03", {"date": "2026-12-02", "n": 200}) is False
    assert feed.baseline_is_current("2026-12-02", "2026-12-03", {"date": "2026-12-03", "n": 200}) is False
    assert feed.baseline_is_current("2026-12-03", "2026-12-03", {"date": "2026-12-03", "n": 200}) is True


def test_jsonl_aggregator_uses_first_open_and_last_close(tmp_path):
    path = tmp_path / "bars.jsonl"
    path.write_text(
        '{"m":"09:15","s":{"ABC":[1,2,0.5,1.5]}}\n'
        '{"m":"09:16","s":{"ABC":[1.5,3,0.4,2.5]}}\n'
    )
    got = ohlc_from_jsonl(path)
    assert got["ABC"] == {"open": 1, "high": 3, "low": 0.4, "close": 2.5}
