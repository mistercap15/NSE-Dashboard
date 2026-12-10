"""The paper-test tracker writes on its own and shouts when it falls behind."""

import datetime as dt
import json
import logging

import pytest

from liveboard.engine import IST
from liveboard.tracker import Tracker, in_window


class FakeSrc:
    def __init__(self, minutes, has=True):
        self._minutes = minutes
        self._has = has

    def has_data(self):
        return self._has

    def bars(self):
        return self._minutes, {}


def _at(h, m, day=10):  # 10 Dec 2026 is a Thursday
    return dt.datetime(2026, 12, day, h, m, tzinfo=IST)


def _make(tmp_path, clock, src, writes, stuck_first=False):
    calls = {"cleared": 0, "feeds": 0}

    def feed(_src, mode, session, t, prev, root):
        calls["feeds"] += 1
        if stuck_first and calls["feeds"] == 1:
            return {}  # simulates a cached result that never reached the disk
        p = tmp_path / "papertest"
        p.mkdir(exist_ok=True)
        through = _src.bars()[0][-1]
        (p / f"{session}.json").write_text(json.dumps({"updated_at": through, "ideas": []}))
        writes.append(through)
        return {}

    t = Tracker(now=lambda: clock["now"], live_source=lambda s: src, feed=feed,
                prev_book=lambda s: None, clear_cache=lambda: calls.__setitem__("cleared", calls["cleared"] + 1),
                data_root=tmp_path)
    return t, calls


def test_window():
    assert in_window(_at(9, 15))
    assert in_window(_at(15, 45))
    assert not in_window(_at(9, 0))
    assert not in_window(_at(16, 0))
    assert not in_window(_at(11, 0, day=12))  # Saturday


def test_tick_writes_without_any_client(tmp_path):
    writes = []
    clock = {"now": _at(13, 5)}
    t, calls = _make(tmp_path, clock, FakeSrc(["13:03", "13:04"]), writes)
    t.tick()
    assert writes == ["13:04"]
    assert t.status["saved_through"] == "13:04"
    assert t.status["stalls"] == 0
    assert calls["cleared"] == 0


def test_tick_does_nothing_outside_session(tmp_path):
    writes = []
    clock = {"now": _at(18, 0)}
    t, _ = _make(tmp_path, clock, FakeSrc(["15:29"]), writes)
    t.tick()
    assert writes == []


def test_stall_is_logged_loudly_and_rebuilt(tmp_path, caplog):
    writes = []
    clock = {"now": _at(13, 5)}
    t, calls = _make(tmp_path, clock, FakeSrc(["13:03", "13:04"]), writes, stuck_first=True)
    # a stale file from earlier is on disk
    (tmp_path / "papertest").mkdir()
    (tmp_path / "papertest" / "2026-12-10.json").write_text(json.dumps({"updated_at": "12:53", "ideas": []}))
    with caplog.at_level(logging.ERROR, logger="liveboard.tracker"):
        # the logger has propagate off; attach caplog's handler directly
        logging.getLogger("liveboard.tracker").addHandler(caplog.handler)
        try:
            t.tick()
        finally:
            logging.getLogger("liveboard.tracker").removeHandler(caplog.handler)
    assert any("PAPER TEST STALL" in r.message for r in caplog.records)
    assert calls["cleared"] == 1
    assert writes == ["13:04"]
    assert t.status["stalls"] == 1


def test_unrecoverable_stall_raises(tmp_path):
    clock = {"now": _at(13, 5)}

    def feed(*a, **k):
        return {}

    (tmp_path / "papertest").mkdir()
    (tmp_path / "papertest" / "2026-12-10.json").write_text(json.dumps({"updated_at": "12:53", "ideas": []}))
    t = Tracker(now=lambda: clock["now"], live_source=lambda s: FakeSrc(["13:04"]), feed=feed,
                prev_book=lambda s: None, clear_cache=lambda: None, data_root=tmp_path)
    with pytest.raises(RuntimeError):
        t.tick()


def test_health_reports_tracker():
    from liveboard.app import health

    assert "papertest_tracker" in health()
