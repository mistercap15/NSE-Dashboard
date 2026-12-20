# Seed history

`feed.py` stitches expired-contract 15m bars from this folder (`seed_manifest.csv` plus
`{NAME}_{EXPIRY}.csv.gz`). The verified paper-trader seed files were not bundled with
the uploaded modules.

On the droplet, either:

1. Copy the original seed CSVs from the research ledger into this folder, or
2. Leave the empty manifest. `feed.contracts()` then uses the live Upstox MCX master
   only, and `feed.refresh()` pulls ~120 days of 15m history for active contracts.

T2-B1 needs ~50 completed sessions for EMA50. After the first successful refresh the
cache under `cache/` is enough to keep going.
