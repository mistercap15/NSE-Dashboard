#!/usr/bin/env python3
"""Unit tests for the SMC trade-state machine. No network, no tokens."""
from __future__ import annotations

import datetime as dt
import json
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smc_state import (  # noqa: E402
    KEEP_TRADING_DAYS,
    decide_status,
    map_raw_status,
    merge_state,
    setup_id,
    trading_days_between,
)


IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def raw(**kw):
    base = dict(
        symbol="GODREJCP",
        status="Watch",
        zone_type="FVG",
        zone_low=900.5,
        zone_high=911.1,
        zone_born="2026-11-20",
        entry_ref=911.1,
        trigger=911.1,
        in_zone=False,
        stop=894.17,
        risk_pct=1.86,
        t1=963.0,
        t1_basis="bear FVG",
        t2=1118.0,
        t2_basis="next swing high",
        rr_t1=3.07,
        rr_t2=12.22,
        lot=500,
        risk_per_lot=8465.91,
        close=918.9,
        bar_high=922.0,
        bar_low=910.0,
        why=["Unfilled bull FVG 900.5-911.1"],
        score=7.5,
    )
    base.update(kw)
    return base


def scan(setups, asof="2026-11-27", prices=None, generated="2026-11-27T16:45:00+05:30"):
    return {
        "asof": asof,
        "generated": generated,
        "universe": 218,
        "setups": setups,
        "prices": prices or {},
        "rules": {"min_rr": 1.2},
        "sources": {"upstox": 218},
        "runtime_s": 1.2,
    }


class IdAndMap(unittest.TestCase):
    def test_setup_id_includes_zone_birth(self):
        self.assertEqual(setup_id(raw()), "GODREJCP:FVG:900.5:911.1:2026-11-20")

    def test_map_raw(self):
        self.assertEqual(map_raw_status("Ready now"), "ready")
        self.assertEqual(map_raw_status("Watch"), "watch")
        self.assertEqual(map_raw_status("Watch (approaching)"), "watch")


class TradingDays(unittest.TestCase):
    def test_skips_weekend(self):
        # Friday 27 Nov 2026 -> Monday 30 Nov is 1 trading day
        self.assertEqual(
            trading_days_between(dt.date(2026, 11, 27), dt.date(2026, 11, 30)),
            1,
        )

    def test_skips_holiday(self):
        # Mon 16 Nov to Tue 17 Nov, with Mon a holiday, is 1 day (Tue)
        self.assertEqual(
            trading_days_between(
                dt.date(2026, 11, 16),
                dt.date(2026, 11, 17),
                holidays={"2026-11-17"},
            ),
            0,
        )

    def test_ten_weekdays(self):
        start = dt.date(2026, 11, 16)  # Monday
        end = start
        # 10 weekdays later is Mon 30 Nov
        self.assertEqual(trading_days_between(start, dt.date(2026, 11, 30)), 10)


class DecideStatus(unittest.TestCase):
    def test_fresh_watch(self):
        st, reached = decide_status(None, "Watch", raw())
        self.assertEqual(st, "watch")
        self.assertIsNone(reached)

    def test_fresh_ready(self):
        st, reached = decide_status(None, "Ready now", raw(status="Ready now", in_zone=True, close=905))
        self.assertEqual(st, "ready")

    def test_ready_stops_out(self):
        prev = {"status": "ready", "stop": 894.17}
        row = raw(status="Ready now", bar_low=890, close=900)
        st, _ = decide_status(prev, "Ready now", row)
        self.assertEqual(st, "stopped")

    def test_ready_hits_t1(self):
        prev = {"status": "ready"}
        row = raw(status="Ready now", bar_high=970, close=965)
        st, reached = decide_status(prev, "Ready now", row)
        self.assertEqual(st, "target_hit")
        self.assertEqual(reached, "t1")

    def test_ready_hits_t2(self):
        prev = {"status": "triggered"}
        row = raw(bar_high=1120, close=1120)
        st, reached = decide_status(prev, "Watch", row)
        self.assertEqual(st, "target_hit")
        self.assertEqual(reached, "t2")

    def test_ready_leaves_zone_up_becomes_triggered(self):
        prev = {"status": "ready"}
        row = raw(status="Watch", close=920, bar_high=922, bar_low=915)
        st, _ = decide_status(prev, "Watch", row)
        self.assertEqual(st, "triggered")

    def test_watch_does_not_stop_out(self):
        # A watch that wick-tags the stop without ever being ready stays a watch.
        st, _ = decide_status(None, "Watch", raw(bar_low=890))
        self.assertEqual(st, "watch")

    def test_closed_stays_closed(self):
        prev = {"status": "stopped", "target_reached": None}
        st, _ = decide_status(prev, "Watch", raw())
        self.assertEqual(st, "stopped")


class MergeState(unittest.TestCase):
    def setUp(self):
        self.now = dt.datetime(2026, 11, 27, 16, 45, tzinfo=IST)

    def test_first_scan_watch(self):
        out = merge_state(None, scan([raw()]), now=self.now)
        self.assertEqual(out["version"], 1)
        self.assertEqual(out["counts"]["watch"], 1)
        self.assertEqual(out["setups"][0]["status"], "watch")
        self.assertEqual(out["setups"][0]["status_label"], "Watch")
        self.assertTrue(out["setups"][0]["id"].startswith("GODREJCP:"))
        self.assertIn("tradingview.com/chart/?symbol=NSE:GODREJCP", out["setups"][0]["chart_url"])
        self.assertIsInstance(out["setups"][0]["in_zone"], bool)
        self.assertFalse(out["setups"][0]["in_zone"])

    def test_approaching_label(self):
        out = merge_state(None, scan([raw(status="Watch (approaching)")]), now=self.now)
        self.assertEqual(out["setups"][0]["status"], "watch")
        self.assertEqual(out["setups"][0]["status_label"], "Watch (approaching)")
        self.assertTrue(out["setups"][0]["approaching"])

    def test_watch_promoted_to_ready(self):
        first = merge_state(None, scan([raw()]), now=self.now)
        nxt = merge_state(
            first,
            scan([raw(status="Ready now", in_zone=True, close=905, bar_low=900)]),
            now=self.now + dt.timedelta(hours=1),
        )
        self.assertEqual(nxt["setups"][0]["status"], "ready")
        self.assertEqual(nxt["setups"][0]["first_seen"], first["setups"][0]["first_seen"])

    def test_ready_then_stop(self):
        first = merge_state(None, scan([raw(status="Ready now", in_zone=True, close=905)]), now=self.now)
        nxt = merge_state(
            first,
            scan([raw(status="Ready now", close=890, bar_low=890, bar_high=906)]),
            now=self.now + dt.timedelta(hours=1),
        )
        self.assertEqual(nxt["setups"][0]["status"], "stopped")
        self.assertEqual(nxt["counts"]["closed"], 1)
        self.assertIsNotNone(nxt["setups"][0]["closed_at"])

    def test_ready_then_leave_zone_triggers(self):
        first = merge_state(None, scan([raw(status="Ready now", in_zone=True, close=905)]), now=self.now)
        nxt = merge_state(
            first,
            scan([raw(status="Watch", close=920, bar_low=906, bar_high=922)]),
            now=self.now + dt.timedelta(hours=1),
        )
        self.assertEqual(nxt["setups"][0]["status"], "triggered")
        self.assertEqual(nxt["counts"]["active"], 1)

    def test_triggered_off_scan_stays_until_stop(self):
        first = merge_state(None, scan([raw(status="Ready now", in_zone=True, close=905)]), now=self.now)
        live = merge_state(
            first,
            scan([raw(status="Watch", close=920, bar_low=906, bar_high=922)]),
            now=self.now + dt.timedelta(hours=1),
        )
        self.assertEqual(live["setups"][0]["status"], "triggered")
        # Next scan: no longer qualified, prices tag the stop.
        gone = merge_state(
            live,
            scan([], prices={"GODREJCP": {"close": 880, "high": 900, "low": 880, "date": "2026-11-28"}}),
            now=self.now + dt.timedelta(days=1),
        )
        self.assertEqual(len(gone["setups"]), 1)
        self.assertEqual(gone["setups"][0]["status"], "stopped")

    def test_watch_disappears_invalidated(self):
        first = merge_state(None, scan([raw()]), now=self.now)
        nxt = merge_state(first, scan([]), now=self.now + dt.timedelta(hours=1))
        self.assertEqual(nxt["setups"][0]["status"], "invalidated")
        self.assertEqual(nxt["counts"]["closed"], 1)

    def test_frozen_levels_after_trigger(self):
        first = merge_state(
            None,
            scan([raw(status="Ready now", in_zone=True, close=905, stop=894.17, t1=963.0)]),
            now=self.now,
        )
        moved = merge_state(
            first,
            scan([raw(status="Watch", close=920, bar_low=906, bar_high=922, stop=880.0, t1=1000.0)]),
            now=self.now + dt.timedelta(hours=1),
        )
        self.assertEqual(moved["setups"][0]["status"], "triggered")
        self.assertEqual(moved["setups"][0]["stop"], 894.17)
        self.assertEqual(moved["setups"][0]["t1"], 963.0)

    def test_closed_dropped_after_10_trading_days(self):
        first = merge_state(None, scan([raw(status="Ready now", in_zone=True, close=905)]), now=self.now)
        stopped = merge_state(
            first,
            scan([raw(status="Ready now", close=890, bar_low=890, bar_high=906)]),
            now=self.now,
        )
        self.assertEqual(stopped["setups"][0]["status"], "stopped")
        later = merge_state(
            stopped,
            scan([]),
            now=dt.datetime(2026, 12, 11, 16, 45, tzinfo=IST),  # well past 10 weekdays
        )
        self.assertEqual(later["setups"], [])
        self.assertEqual(later["counts"]["closed"], 0)

    def test_closed_kept_before_window_elapses(self):
        first = merge_state(None, scan([raw(status="Ready now", in_zone=True, close=905)]), now=self.now)
        stopped = merge_state(
            first,
            scan([raw(status="Ready now", close=890, bar_low=890, bar_high=906)]),
            now=self.now,
        )
        mid = merge_state(
            stopped,
            scan([]),
            now=dt.datetime(2026, 12, 4, 16, 45, tzinfo=IST),  # 5 weekdays later
        )
        self.assertEqual(len(mid["setups"]), 1)
        self.assertEqual(mid["setups"][0]["status"], "stopped")

    def test_payload_is_json_serialisable_and_bool(self):
        out = merge_state(None, scan([raw(in_zone=False)]), now=self.now)
        text = json.dumps(out)
        back = json.loads(text)
        self.assertIs(back["setups"][0]["in_zone"], False)
        self.assertNotEqual(back["setups"][0]["in_zone"], "False")

    def test_keep_constant(self):
        self.assertEqual(KEEP_TRADING_DAYS, 10)


if __name__ == "__main__":
    unittest.main()
