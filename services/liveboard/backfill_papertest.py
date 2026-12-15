#!/usr/bin/env python3
"""Write confirm-v1 paper-test files for sessions that are already on disk.

The scorecard is marked backfilled: true. Nothing here places an order.

If a papertest or signals file for that date already exists, it is copied to
data/papertest/snapshots/ or data/signals/snapshots/ before the papertest file
is replaced. A GET /api/signals replay of a past date does not write either
file; this script is the intentional rewrite.

On the droplet, from /opt/liveboard, with the recorder's bars still present:

  LIVEBOARD_DATA=/opt/liveboard/data LIVEFEED_ROOT=/opt/livefeed \
    .venv/bin/python backfill_papertest.py 2026-12-04 2026-12-07 2026-12-08

Each date is read the same way /api/signals?replay=DATE&t=15:15 is: replay.json
if it exists, otherwise live/bars_1m_<date>.jsonl.
"""

from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from liveboard.app import DATA_ROOT, LIVEFEED_ROOT, pick_source  # noqa: E402
from liveboard.papertest import save_paper  # noqa: E402
from liveboard.zones.actions import walk_session  # noqa: E402
from liveboard.zones.prevday import load_prev_book  # noqa: E402
from liveboard.zones.signals import book_from_source  # noqa: E402

DEFAULT_DAYS = ("2026-12-04", "2026-12-07", "2026-12-08")


def backfill(day: str) -> dict:
    src, _mode, session = pick_source(day)
    book, _end = book_from_source(src, "15:29", load_prev_book(LIVEFEED_ROOT, session))
    signals, _rows = walk_session(book, session, through="15:15")
    path = save_paper(DATA_ROOT, session, signals, "15:15", backfilled=True)
    fills = [s for s in signals if s.get("fill_time")]
    wins = sum(1 for s in fills if s.get("result") == "W")
    losses = sum(1 for s in fills if s.get("result") == "L")
    net = round(sum(float(s.get("r") or 0) for s in fills), 2)
    return {
        "session": session,
        "path": str(path),
        "ideas": len(signals),
        "fills": len(fills),
        "wins": wins,
        "losses": losses,
        "net_r": net,
    }


def main(argv: list[str]) -> int:
    days = argv or list(DEFAULT_DAYS)
    for day in days:
        row = backfill(day)
        print(
            f"{row['session']} ideas={row['ideas']} fills={row['fills']} "
            f"W={row['wins']} L={row['losses']} R={row['net_r']} -> {row['path']} "
            f"(existing papertest and signals files snapshotted first)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
