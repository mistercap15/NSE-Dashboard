#!/usr/bin/env python3
"""Refresh SMC and pattern snapshots from the recorder. Nice this; it is not the API.

  python scan_intraday.py                 # whatever is due right now
  python scan_intraday.py --tf 15m        # one timeframe
  python scan_intraday.py --session 2026-12-08 --tf 15m --t 11:30
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from liveboard.engine import now_ist  # noqa: E402
from liveboard.scan.job import TFS, due, is_holiday, scan_session, write_scan  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", choices=[*TFS, "due"], default="due")
    ap.add_argument("--session", default="")
    ap.add_argument("--t", default="")
    args = ap.parse_args(argv)
    livefeed = Path(os.environ.get("LIVEFEED_ROOT", "/opt/livefeed"))
    data = Path(os.environ.get("LIVEBOARD_DATA", str(BASE / "data")))
    now = now_ist()
    session = args.session or now.date().isoformat()
    want = list(TFS) if args.tf == "due" else [args.tf]
    if args.tf == "due":
        if is_holiday(livefeed, session):
            print("holiday", file=sys.stderr)
            return 0
        want = [tf for tf in TFS if due(now, tf)]
    if not want:
        print("nothing due", file=sys.stderr)
        return 0
    for tf in want:
        payload = scan_session(livefeed, data, session, tf, through=args.t or None)
        write_scan(data, tf, payload)
        smc = payload["smc"]
        print(
            f"{tf} setups={len(smc['setups'])} patterns={payload['patterns']['n_hits']} "
            f"in {smc['runtime_s']}s",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
