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


if __name__ == "__main__":
    unittest.main()
