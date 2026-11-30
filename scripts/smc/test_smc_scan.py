#!/usr/bin/env python3
"""Scanner helpers: JSON bools, IST timestamps, no box paths. No network, no tokens."""
from __future__ import annotations

import datetime as dt
import json
import unittest
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import smc_scan  # noqa: E402


class Jsonable(unittest.TestCase):
    def test_numpy_bool_becomes_json_bool(self):
        import numpy as np
        payload = smc_scan.jsonable({"in_zone": np.bool_(False), "ok": np.bool_(True)})
        text = json.dumps(payload)
        back = json.loads(text)
        self.assertIs(back["in_zone"], False)
        self.assertIs(back["ok"], True)
        self.assertNotIn("False", text)

    def test_plain_bool_stays_bool(self):
        back = json.loads(json.dumps(smc_scan.jsonable({"in_zone": False})))
        self.assertIs(back["in_zone"], False)


class Timezone(unittest.TestCase):
    def test_now_ist_has_offset(self):
        stamp = smc_scan.now_ist().isoformat(timespec="seconds")
        self.assertTrue(stamp.endswith("+05:30"), stamp)


class Paths(unittest.TestCase):
    def test_no_box_paths(self):
        src = Path(smc_scan.__file__).read_text()
        self.assertNotIn("/home/box/dalal-desk", src)
        self.assertNotIn("/workspace/sat1128", src)
        self.assertNotIn("/workspace/quantlab/data/upstox", src)


class SessionRange(unittest.TestCase):
    def test_widens_with_later_hourly(self):
        import pandas as pd
        d1 = pd.DataFrame(
            {"open": [10], "high": [12], "low": [9], "close": [11], "volume": [1]},
            index=pd.to_datetime(["2026-11-27"]),
        )
        h1 = pd.DataFrame(
            {"open": [11, 12], "high": [11.5, 14], "low": [10.5, 8.5], "close": [11, 13], "volume": [1, 1]},
            index=pd.to_datetime(["2026-11-27 10:15", "2026-11-27 14:15"]),
        )
        high, low = smc_scan.session_range(d1, h1)
        self.assertEqual(high, 14)
        self.assertEqual(low, 8.5)


def _h1(stamps, closes):
    import pandas as pd
    return pd.DataFrame(
        {"open": closes, "high": [c + 1 for c in closes], "low": [c - 1 for c in closes],
         "close": closes, "volume": [1] * len(closes)},
        index=pd.to_datetime(stamps),
    )


class Intraday(unittest.TestCase):
    def test_closed_1h_drops_forming_bar(self):
        h1 = _h1(["2026-11-30 09:15", "2026-11-30 10:15", "2026-11-30 11:15"], [10, 11, 12])
        now = dt.datetime(2026, 11, 30, 11, 20)
        out = smc_scan.closed_1h(h1, now)
        self.assertEqual([str(t) for t in out.index], ["2026-11-30 09:15:00", "2026-11-30 10:15:00"])

    def test_closed_1h_last_bar_closes_at_1530(self):
        h1 = _h1(["2026-11-30 14:15", "2026-11-30 15:15"], [10, 11])
        self.assertEqual(len(smc_scan.closed_1h(h1, dt.datetime(2026, 11, 30, 15, 29))), 1)
        self.assertEqual(len(smc_scan.closed_1h(h1, dt.datetime(2026, 11, 30, 15, 31))), 2)

    def test_merge_bars_appends_today_and_dedupes(self):
        hist = _h1(["2026-11-27 14:15", "2026-11-27 15:15"], [10, 11])
        live = _h1(["2026-11-27 15:15", "2026-11-30 09:15"], [99, 12])
        out = smc_scan.merge_bars(hist, live)
        self.assertEqual(len(out), 3)
        self.assertEqual(float(out.loc["2026-11-27 15:15", "close"]), 99)
        self.assertEqual(float(out["close"].iloc[-1]), 12)

    def test_collect_prices_uses_latest_hourly_close(self):
        import pandas as pd
        d1 = pd.DataFrame(
            {"open": [10], "high": [12], "low": [9], "close": [11], "volume": [1]},
            index=pd.to_datetime(["2026-11-27"]),
        )
        h1 = _h1(["2026-11-27 15:15", "2026-11-30 09:15", "2026-11-30 10:15"], [11, 13, 14])
        px = smc_scan.collect_prices({"X": {"1d": d1, "1h": h1}})["X"]
        self.assertEqual(px["close"], 14)
        self.assertEqual(px["date"], "2026-11-30")
        self.assertEqual(px["high"], 15)

    def test_collect_prices_without_today_keeps_daily_close(self):
        import pandas as pd
        d1 = pd.DataFrame(
            {"open": [10], "high": [12], "low": [9], "close": [11], "volume": [1]},
            index=pd.to_datetime(["2026-11-27"]),
        )
        h1 = _h1(["2026-11-27 15:15"], [11.5])
        px = smc_scan.collect_prices({"X": {"1d": d1, "1h": h1}})["X"]
        self.assertEqual(px["close"], 11)
        self.assertEqual(px["date"], "2026-11-27")


if __name__ == "__main__":
    unittest.main()
