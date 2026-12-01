#!/usr/bin/env python3
"""Pattern scanner publish rules and a synthetic W. No network, no tokens."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scan_patterns as sp  # noqa: E402


def _hit(**kw):
    base = dict(
        symbol="TEST", pattern="Bull flag", direction="long", stage="breakout",
        neckline=110.0, target=130.0, invalidation=100.0, last_close=112.0,
        start="2026-10-01", end="2026-11-01", quality=80.0, notes="",
        breakout_date="2026-11-02",
    )
    base.update(kw)
    return sp.Hit(**base)


class RewardRisk(unittest.TestCase):
    def test_long_and_short(self):
        self.assertEqual(sp.reward_risk("long", 112, 130, 100), 1.5)
        self.assertEqual(sp.reward_risk("short", 108, 90, 120), 1.5)

    def test_non_positive_risk_is_none(self):
        self.assertIsNone(sp.reward_risk("long", 99, 130, 100))
        self.assertIsNone(sp.reward_risk("flat", 112, 130, 100))

    def test_row_uses_rounded_prices(self):
        row = _hit(last_close=1121.04, target=1270.26, invalidation=994.34).row()
        self.assertEqual(row["last_close"], 1121.04)
        self.assertIn("rr", row)
        self.assertGreater(row["rr"], 0.8)
        self.assertEqual(list(row).index("rr"), list(row).index("last_close") + 1)


class PublishFilter(unittest.TestCase):
    def test_forming_flag_is_omitted(self):
        forming = _hit(stage="forming", quality=95, breakout_date=None)
        live = _hit(stage="breakout", quality=80)
        kept = sp._select_hits([forming, live])
        self.assertEqual([h.stage for h in kept], ["breakout"])

    def test_payload_shape_and_no_swings(self):
        h = _hit(pattern="W / double bottom", stage="retest", quality=83)
        h.points = {"kind": "W", "a": (1, 100.0), "swings": [(1, 2, "L")], "neck": 110.0}
        payload = sp.build_payload([h], "2026-12-01", "2026-12-01T13:00:00+05:30", 1, 1.0, {}, False)
        text = json.dumps(payload)
        self.assertNotIn("swings", text)
        hit = payload["hits"][0]
        for key in (
            "symbol", "pattern", "direction", "stage", "neckline", "target",
            "invalidation", "last_close", "rr", "start", "end", "quality",
            "notes", "breakout_date", "points",
        ):
            self.assertIn(key, hit)
        self.assertEqual(hit["points"]["a"], [1, 100.0])
        self.assertEqual(payload["filters"]["lookback"], 252)
        self.assertIn("no forming flags", payload["publish_note"])


class Paths(unittest.TestCase):
    def test_no_box_paths(self):
        src = Path(sp.__file__).read_text()
        self.assertNotIn("/home/box", src)
        self.assertNotIn("matplotlib", src)
        self.assertNotIn("dalal-desk", src)


def _textbook_w() -> pd.DataFrame:
    """Two similar lows, a neckline between them, a breakout, then a retest."""
    n = 180
    close = np.full(n, 110.0)

    def seg(a, b, pa, pb):
        for i in range(a, b + 1):
            close[i] = pa + (pb - pa) * ((i - a) / (b - a))

    seg(0, 80, 120, 100)
    seg(80, 105, 100, 130)
    seg(105, 130, 130, 101)
    seg(130, 150, 101, 140)
    seg(150, 179, 140, 129)
    idx = pd.bdate_range("2025-06-02", periods=n)
    return pd.DataFrame(
        {
            "open": close,
            "high": close + 0.4,
            "low": close - 0.4,
            "close": close,
            "volume": np.ones(n),
        },
        index=idx,
    )


class SyntheticDoubleBottom(unittest.TestCase):
    def test_retest_w_is_detected(self):
        hits = sp.scan_symbol("SYN", _textbook_w(), "fixture")
        ws = [h for h in hits if h.pattern == "W / double bottom" and h.stage == "retest"]
        self.assertTrue(ws, [f"{h.pattern}/{h.stage}/{h.neckline:.1f}" for h in hits])
        kept = sp._select_hits(ws)
        self.assertTrue(kept)
        self.assertGreater(kept[0].row()["rr"], 0)


if __name__ == "__main__":
    unittest.main()
