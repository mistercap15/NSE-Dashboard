#!/usr/bin/env python3
"""Scan chart patterns and optionally publish patterns.json.

This is the GitHub Actions entry point. It writes
data/patterns/patterns.json on the private data repo (same repo and branch
as the SMC snapshot). Tokens are never printed.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "smc"))

import smc_scan  # noqa: E402
from scan_patterns import run  # noqa: E402


def _env(name: str, default: str) -> str:
    return os.environ.get(name) or default


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--asof", default="")
    ap.add_argument("--outdir", default="")
    ap.add_argument("--publish", action="store_true", help="Write the payload to the private data repo")
    a = ap.parse_args()

    try:
        payload = run(
            symbols=a.symbols,
            offline=a.offline,
            asof=a.asof,
            outdir=a.outdir or None,
        )
    except Exception as e:
        print("Pattern scan failed:", smc_scan.scrub(str(e)), file=sys.stderr)
        sys.exit(1)

    print(
        f"patterns {payload['n_hits']} hits  asof {payload['asof']}  "
        f"session_in_progress={payload['session_in_progress']}",
        file=sys.stderr,
    )

    if not a.publish:
        return

    from publish_smc import put_file, scrub
    repo = _env("SMC_DATA_REPO", "mistercap15/nse-data-mcp")
    branch = _env("SMC_DATA_BRANCH", "smc-data")
    path = _env("PATTERNS_DATA_PATH", "data/patterns/patterns.json")
    try:
        put_file(
            repo,
            path,
            branch,
            payload,
            message=f"chore: refresh chart patterns as of {payload.get('asof')} ({payload.get('generated')})",
        )
        print(f"Published to {repo}@{branch}:{path}", file=sys.stderr)
    except Exception as e:
        print("Publish failed:", scrub(smc_scan.scrub(str(e))), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
