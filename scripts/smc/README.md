# SMC F&O setups

Builds the live SMC long-setup list that the mobile app and `GET /api/smc` show.

The scanner is a parameterized port of the Dalal Street Desk SMC v3 (Clean preset) engine. It does **not** run inside a Vercel request (a full universe pass takes a few minutes). A weekday GitHub Action runs it and writes the result to a **private** repo. The public NSE-Dashboard repo never receives the trade levels.

## What runs where

- `smc_scan.py` — fetch daily + 1h bars (Upstox analytics token, yfinance fallback) and score setups.
- `smc_state.py` — Watch / Ready / Triggered / Stopped / Target hit / Invalidated, keeping closed rows for 10 trading days.
- `run_smc.py` — the Actions entry point: scan, merge state, write `smc_setups.json`, optionally publish.
- `publish_smc.py` — read/write that file on the private repo via the GitHub Contents API.
- `.github/workflows/refresh-smc-setups.yml` — weekdays every 30 minutes, off the hour, 9:07 AM–4:07 PM IST, plus EOD passes at 4:53 PM and 6:23 PM IST. Also `workflow_dispatch` and `repository_dispatch` (type `refresh-smc`). Intraday runs merge today's closed 1h bars from Upstox's intraday endpoint, because `/historical-candle` never returns the current session. The same job then runs the daily chart-pattern scan (`scripts/patterns/run_patterns.py --publish`) into `data/patterns/patterns.json`. That step is `continue-on-error`, so a pattern failure leaves the SMC publish in place.

## Secrets you must add

### 1. Already present (confirm, do not rotate unless it fails)

`UPSTOX_ANALYTICS_TOKEN` is already a GitHub Actions secret on `mistercap15/NSE-Dashboard` (the monthly seasonality refresh uses it) and a Vercel env var on the dashboard project (live quotes). The SMC workflow reuses the Actions secret. It is a 1-year, read-only, any-IP market-data token. It is **not** the daily OAuth token that expires at 03:30 IST.

### 2. New: `SMC_DATA_GITHUB_TOKEN`

A fine-scoped GitHub personal access token (fine-grained PAT) with:

- Resource: the private repo `mistercap15/nse-data-mcp` only
- Permissions: **Contents: Read and write**
- No other scopes

Add the same token in **two** places:

1. **GitHub → `mistercap15/NSE-Dashboard` → Settings → Secrets and variables → Actions → `SMC_DATA_GITHUB_TOKEN`**  
   so the workflow can fetch the previous snapshot and write the new one.
2. **Vercel → NSE-Dashboard project → Settings → Environment Variables → `SMC_DATA_GITHUB_TOKEN`**  
   (Production, and Preview if you want preview deploys to serve the list). Then **redeploy** the dashboard so `GET /api/smc` can read the file. Env changes on Vercel do not apply until a deploy.

Optional overrides (Actions and/or Vercel; defaults are shown):

- `SMC_DATA_REPO=mistercap15/nse-data-mcp`
- `SMC_DATA_BRANCH=smc-data`  (a data-only branch; writing it does not deploy the MCP server)
- `SMC_DATA_PATH=data/smc/smc_setups.json`

Never commit this token, never put it in `next.config.js` `env`, and never log it. The publisher scrubs it from error text.

## Local run

```bash
# Cache dir defaults to scripts/smc/.cache (gitignored)
SMC_DATA_DIR=/tmp/smc-cache python scripts/smc/run_smc.py --offline   # reuse cached bars
python scripts/smc/run_smc.py                                         # fresh fetch, needs UPSTOX_ANALYTICS_TOKEN
python scripts/smc/test_smc_state.py
python scripts/smc/test_smc_scan.py
```

`--publish` is what Actions uses. It requires `SMC_DATA_GITHUB_TOKEN`.

## After merge

1. Add the PAT in both places above and redeploy Vercel.
2. Run **Refresh SMC setups** once from the Actions tab (`workflow_dispatch`) so the `smc-data` branch and the first snapshot exist.
3. Open `/api/smc` while signed in (PIN). You should see `setups` and a `generated` timestamp in IST.
4. Ship the mobile PR with `eas update` (no new APK).

## If GitHub's scheduler keeps skipping runs

GitHub `schedule` triggers are best-effort. On this repo they have been dropped or
delayed by hours (the daily lot-size job ran once in its first 11 days). The workflow
also listens for `repository_dispatch`, so any outside scheduler can start it:

```bash
curl -X POST https://api.github.com/repos/mistercap15/NSE-Dashboard/dispatches \
  -H "Authorization: Bearer $DISPATCH_TOKEN" \
  -H "Accept: application/vnd.github+json" \
  -d '{"event_type":"refresh-smc"}'
```

`DISPATCH_TOKEN` is a fine-grained PAT on **only** NSE-Dashboard with **Contents: Read and write**
(required by the dispatches endpoint). Keep it in the scheduler's secret store, never in this repo.
