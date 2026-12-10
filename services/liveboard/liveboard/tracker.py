"""Background paper-test tracker.

Before this existed the paper-test file was only written as a side effect of a
client polling /api/signals or /api/actions. When the phone app was closed the
file stopped updating, and an open trade was never closed (10 Dec 2026 stalled
at 12:53 and PHOENIXLTD stayed "open" with no exit).

The tracker now ticks on its own during the session, so the file does not depend
on anyone looking at the board. It also watches itself: if the last saved minute
falls behind the recorder's latest bar it logs an ERROR and rebuilds from scratch.
Paper only. Nothing here places an order.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import sys
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger("liveboard.tracker")
if not log.handlers:
    _h = logging.StreamHandler(sys.stderr)
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(_h)
    log.setLevel(logging.INFO)
    log.propagate = False

TICK_EVERY_S = 30
STALL_MINUTES = 3        # saved file this many minutes behind the recorder = stall
TICK_TIMEOUT_S = 120     # one tick should take seconds; longer than this is a hang
HEARTBEAT_EVERY_S = 900
WINDOW_START = dt.time(9, 15)
WINDOW_END = dt.time(15, 50)  # last bars land 15:29; leaves time to write the closed file


def _mins(hhmm: str | None) -> int | None:
    try:
        h, m = str(hhmm).split(":")[:2]
        return int(h) * 60 + int(m)
    except Exception:
        return None


def in_window(now: dt.datetime) -> bool:
    return now.weekday() < 5 and WINDOW_START <= now.time() <= WINDOW_END


class Tracker:
    """Calls the same signal feed the API uses, so the saved file is identical."""

    def __init__(self, *, now: Callable[[], dt.datetime], live_source: Callable[[str], object],
                 feed: Callable[..., dict], prev_book: Callable[[str], dict | None],
                 clear_cache: Callable[[], None], data_root: Path):
        self.now = now
        self.live_source = live_source
        self.feed = feed
        self.prev_book = prev_book
        self.clear_cache = clear_cache
        self.data_root = Path(data_root)
        self.status: dict = {"last_tick": None, "last_ok": None, "last_error": None,
                             "stalls": 0, "ticks": 0, "saved_through": None}
        self._last_heartbeat = 0.0

    def saved_through(self, session: str) -> str | None:
        p = self.data_root / "papertest" / f"{session}.json"
        try:
            return json.loads(p.read_text()).get("updated_at")
        except Exception:
            return None

    def _run(self, src, session: str) -> None:
        self.feed(src, "live", session, None, self.prev_book(session), self.data_root)

    def tick(self) -> dict:
        now = self.now()
        self.status["last_tick"] = now.isoformat(timespec="seconds")
        self.status["ticks"] += 1
        if not in_window(now):
            return self.status
        session = now.date().isoformat()
        src = self.live_source(session)
        if not src.has_data():
            return self.status
        self._run(src, session)
        latest = None
        minutes, _ = src.bars()
        if minutes:
            latest = minutes[-1]
        saved = self.saved_through(session)
        self.status["saved_through"] = saved
        lag = None if latest is None or saved is None else _mins(latest) - _mins(saved)
        if saved is None or (lag is not None and lag > STALL_MINUTES):
            self.status["stalls"] += 1
            log.error("PAPER TEST STALL: session %s saved through %s but recorder is at %s. "
                      "Clearing the cache and rebuilding.", session, saved, latest)
            self.clear_cache()
            self._run(src, session)
            saved = self.saved_through(session)
            self.status["saved_through"] = saved
            lag = None if latest is None or saved is None else _mins(latest) - _mins(saved)
            if saved is None or (lag is not None and lag > STALL_MINUTES):
                raise RuntimeError(f"paper test still stalled after rebuild: saved {saved}, recorder {latest}")
            log.warning("paper test recovered: saved through %s", saved)
        self.status["last_ok"] = now.isoformat(timespec="seconds")
        self.status["last_error"] = None
        mono = time.monotonic()
        if mono - self._last_heartbeat >= HEARTBEAT_EVERY_S:
            self._last_heartbeat = mono
            log.info("paper test ok: %s saved through %s (recorder %s)", session, saved, latest)
        return self.status

    async def loop(self) -> None:
        log.info("paper test tracker started (every %ss)", TICK_EVERY_S)
        while True:
            try:
                await asyncio.wait_for(asyncio.to_thread(self.tick), timeout=TICK_TIMEOUT_S)
            except asyncio.CancelledError:
                raise
            except asyncio.TimeoutError:
                self.status["last_error"] = f"tick timed out after {TICK_TIMEOUT_S}s"
                log.error("PAPER TEST TRACKER HUNG: a tick took longer than %ss", TICK_TIMEOUT_S)
            except Exception as e:  # keep the loop alive whatever happens
                self.status["last_error"] = f"{type(e).__name__}: {e}"
                log.exception("PAPER TEST TRACKER ERROR")
            await asyncio.sleep(TICK_EVERY_S)
