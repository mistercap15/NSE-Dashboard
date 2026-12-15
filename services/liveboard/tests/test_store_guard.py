"""A replay of a closed past session must not rewrite stored paper-test files."""

import datetime as dt
import json

from liveboard.engine import IST
from liveboard.papertest import idea_record, save_paper, snapshot_stored
from liveboard.zones import signals as mod


def _today():
    return dt.datetime(2026, 12, 14, 12, 0, tzinfo=IST)


class _Src:
    kind = "replay"
    minutes = ["09:15", "15:15"]

    def clamp(self, t):
        return t or self.minutes[-1]


def _silence(monkeypatch):
    monkeypatch.setattr(mod, "now_ist", _today)
    monkeypatch.setattr(mod, "book_from_source", lambda src, t, prev: ({}, "15:15"))

    def walk(book, session, config=None, through=None, entry_deadline=None):
        return ([{
            "id": f"{session}:ZZZ:09:55:bullish",
            "symbol": "ZZZ",
            "side": "bullish",
            "grade": "B",
            "rank": 1,
            "time": "09:55",
            "status": "expired",
            "result": "expired",
            "r": 0.0,
            "fill_time": None,
            "shown_at": "10:00",
            "entry": 10,
            "stop": 9,
            "target": 12,
            "rr": 2,
            "zone": {"kind": "fvg", "t": "09:40", "top": 11, "bottom": 10},
            "quality": {"age": "fresh"},
        }], [])

    monkeypatch.setattr("liveboard.zones.actions.walk_session", walk)


def test_replay_of_a_closed_past_session_does_not_overwrite(tmp_path, monkeypatch):
    _silence(monkeypatch)
    mod.clear_pack_cache()
    original = {"session": "2026-12-08", "ideas": [{"symbol": "KEPT", "filled": True}], "closed": True}
    paper = tmp_path / "papertest"
    paper.mkdir()
    paper_file = paper / "2026-12-08.json"
    paper_file.write_text(json.dumps(original))
    signals = tmp_path / "signals"
    signals.mkdir()
    signals_file = signals / "2026-12-08.json"
    signals_file.write_text('{"signals":[{"symbol":"KEPT"}]}')
    before_paper = paper_file.read_bytes()
    before_signals = signals_file.read_bytes()

    out = mod.feed(_Src(), "replay", "2026-12-08", "15:15", None, tmp_path)
    mod.feed(_Src(), "live", "2026-12-08", None, None, tmp_path)

    assert paper_file.read_bytes() == before_paper
    assert signals_file.read_bytes() == before_signals
    assert out["signals"][0]["symbol"] == "ZZZ"
    assert not list((tmp_path / "papertest" / "snapshots").glob("*")) if (tmp_path / "papertest" / "snapshots").exists() else True


def test_replay_does_not_create_a_past_file(tmp_path, monkeypatch):
    _silence(monkeypatch)
    mod.clear_pack_cache()
    mod.feed(_Src(), "replay", "2026-12-07", "15:15", None, tmp_path)
    assert not (tmp_path / "papertest" / "2026-12-07.json").exists()
    assert not (tmp_path / "signals" / "2026-12-07.json").exists()


def test_today_still_saves(tmp_path, monkeypatch):
    _silence(monkeypatch)
    mod.clear_pack_cache()
    mod.feed(_Src(), "replay", "2026-12-14", "10:05", None, tmp_path)
    body = json.loads((tmp_path / "papertest" / "2026-12-14.json").read_text())
    assert body["ideas"][0]["symbol"] == "ZZZ"
    assert body["ideas"][0]["quality"]["age"] == "fresh"
    saved = json.loads((tmp_path / "signals" / "2026-12-14.json").read_text())
    assert saved["signals"][0]["symbol"] == "ZZZ"


def test_backfill_snapshots_existing_files_before_replacing_them(tmp_path):
    old = [{
        "symbol": "OLD", "side": "bullish", "status": "win", "result": "W", "r": 1.0,
        "fill_time": "10:10", "entry_time": "10:10", "entry": 10, "stop": 9, "target": 12,
        "shown_at": "10:00", "grade": "A",
    }]
    save_paper(tmp_path, "2026-12-08", old, "15:15", backfilled=False)
    signals = tmp_path / "signals"
    signals.mkdir()
    (signals / "2026-12-08.json").write_text('{"signals":[{"symbol":"OLD"}]}')
    fresh = [{
        "symbol": "NEW", "side": "bearish", "status": "loss", "result": "L", "r": -1.0,
        "fill_time": "10:20", "entry_time": "10:20", "entry": 20, "stop": 21, "target": 18,
        "shown_at": "10:05", "grade": "B", "quality": {"age": "old", "vwap_side": "below"},
    }]
    save_paper(tmp_path, "2026-12-08", fresh, "15:15", backfilled=True)
    snaps = list((tmp_path / "papertest" / "snapshots").glob("2026-12-08-*.json"))
    signal_snaps = list((tmp_path / "signals" / "snapshots").glob("2026-12-08-*.json"))
    assert len(snaps) == 1 and len(signal_snaps) == 1
    assert json.loads(snaps[0].read_text())["ideas"][0]["symbol"] == "OLD"
    assert "OLD" in signal_snaps[0].read_text()
    current = json.loads((tmp_path / "papertest" / "2026-12-08.json").read_text())
    assert current["ideas"][0]["symbol"] == "NEW"
    assert current["ideas"][0]["quality"]["age"] == "old"
    assert current["backfilled"] is True
    # A later live save must not snapshot again.
    save_paper(tmp_path, "2026-12-08", fresh, "15:20", backfilled=None)
    assert len(list((tmp_path / "papertest" / "snapshots").glob("*.json"))) == 1


def test_snapshot_helper_skips_missing_files(tmp_path):
    assert snapshot_stored(tmp_path, "2026-12-01") == []


def test_idea_record_keeps_quality():
    rec = idea_record({
        "symbol": "AAA", "side": "bullish", "grade": "A", "shown_at": "10:05",
        "fill_time": "10:10", "entry_time": "10:10", "entry": 10, "stop": 9, "target": 12,
        "rr": 2, "result": "W", "r": 2, "status": "win",
        "quality": {"age": "fresh", "time_bucket": "morning"},
    })
    assert rec["quality"]["age"] == "fresh"
    assert rec["side"] == "long"
