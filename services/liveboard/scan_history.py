#!/usr/bin/env python3
"""Fetch the longer candle history the SMC scan needs (see liveboard/scan/history.py).

  python scan_history.py                 # 1d, 1h and 15m for the whole universe
  python scan_history.py --tf 1d         # one timeframe
  python scan_history.py --symbols HINDUNILVR HAVELLS --tf 1h

Run it once a day before the open. It only writes data/scan/hist/.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from liveboard.scan import history  # noqa: E402
from liveboard.scan.job import TFS, _universe  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tf", choices=[*TFS, "all"], default="all")
    ap.add_argument("--symbols", nargs="*", default=[])
    args = ap.parse_args(argv)
    livefeed = Path(os.environ.get("LIVEFEED_ROOT", "/opt/livefeed"))
    data = Path(os.environ.get("LIVEBOARD_DATA", str(BASE / "data")))
    names = args.symbols or _universe(livefeed)
    if not names:
        print("no universe", file=sys.stderr)
        return 1
    for tf in (TFS if args.tf == "all" else [args.tf]):
        meta = history.refresh(data, names, tf)
        print(f"{tf} ok={meta['symbols']} failed={len(meta['failed'])} {meta['failed'][:10]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
