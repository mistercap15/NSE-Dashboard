#!/usr/bin/env python3
"""Run the SMC scanner, merge trade state, write smc_setups.json, optionally publish.

This is the GitHub Actions entry point. It never prints tokens.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from smc_scan import run_scan, now_ist  # noqa: E402
from smc_state import merge_state  # noqa: E402


def _env(name: str, default: str) -> str:
    return os.environ.get(name) or default


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--asof", default="")
    ap.add_argument("--outdir", default="")
    ap.add_argument("--state-in", default="", help="Local previous smc_setups.json (skips GitHub fetch)")
    ap.add_argument("--out", default="", help="Where to write the published payload")
    ap.add_argument("--publish", action="store_true", help="Write the payload to the private data repo")
    ap.add_argument("--no-fetch-state", action="store_true")
    a = ap.parse_args()

    outdir = a.outdir or os.environ.get("SMC_DATA_DIR") or str(HERE / ".cache")
    Path(outdir).mkdir(parents=True, exist_ok=True)

    previous = None
    repo = _env("SMC_DATA_REPO", "mistercap15/nse-data-mcp")
    branch = _env("SMC_DATA_BRANCH", "smc-data")
    path = _env("SMC_DATA_PATH", "data/smc/smc_setups.json")

    if a.state_in:
        previous = json.loads(Path(a.state_in).read_text())
    elif a.publish and not a.no_fetch_state and os.environ.get("SMC_DATA_GITHUB_TOKEN"):
        from publish_smc import get_file, scrub
        try:
            previous, _ = get_file(repo, path, branch)
            print(f"Loaded previous state from {repo}@{branch}:{path}", file=sys.stderr)
        except Exception as e:
            print("Could not load previous state:", scrub(str(e)), file=sys.stderr)
            previous = None

    scan = run_scan(
        symbols=a.symbols,
        offline=a.offline,
        asof=a.asof,
        outdir=outdir,
        write_files=True,
    )
    # The mobile payload must not carry the raw rejected map (200+ names).
    scan_for_merge = {k: v for k, v in scan.items() if k != "rejected"}
    payload = merge_state(previous, scan_for_merge, now=now_ist())

    out_path = Path(a.out) if a.out else Path(outdir) / "smc_setups.json"
    out_path.write_text(json.dumps(payload, indent=1))
    print(
        f"Wrote {out_path} — {payload['counts']['ready']} ready, "
        f"{payload['counts']['watch']} watch, {payload['counts']['active']} active, "
        f"{payload['counts']['closed']} closed",
        file=sys.stderr,
    )

    if a.publish:
        from publish_smc import put_file, scrub
        try:
            put_file(
                repo,
                path,
                branch,
                payload,
                message=f"chore: refresh SMC setups as of {payload.get('asof')} ({payload['generated']})",
            )
            print(f"Published to {repo}@{branch}:{path}", file=sys.stderr)
        except Exception as e:
            print("Publish failed:", scrub(str(e)), file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()
