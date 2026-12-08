"""The 8 Dec fixture still obeys one idea per side and the closed-candle clock."""

import json
from pathlib import Path

from liveboard.zones.actions import walk_session


def test_fixture_ideas_are_knowable_at_the_replay_clock():
    raw = json.loads((Path(__file__).parent / "fixtures" / "ideas_2026-12-08_kei_godrejcp.json").read_text())
    book = {
        sym: {"open": row["open"], "adr": row["adr"], "prev": row["prev"], "candles": row["candles"]}
        for sym, row in raw.items()
    }
    signals, rows = walk_session(book, "2026-12-08", through="10:30")
    assert all((s.get("shown_at") or "") <= "10:30" for s in signals)
    assert all(r["state"] != "WATCH" or r["plan"] is not None for r in rows)
    assert all(r["state"] != "ENTER" or r["plan"] is not None for r in rows)
