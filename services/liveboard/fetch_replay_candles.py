#!/usr/bin/env python3
"""Download 1-minute intraday candles (cash, current-month futures, Nifty, Bank Nifty)
for a completed session, plus daily futures OI for the previous trading day.
Read-only Upstox market data. Token read from env, never printed."""
import json, os, sys, time
from pathlib import Path
from urllib.parse import quote
import requests

BASE = Path(__file__).resolve().parent
SESSION = sys.argv[1] if len(sys.argv) > 1 else "2026-12-04"
PREV = sys.argv[2] if len(sys.argv) > 2 else "2026-12-03"
OUT = BASE / "replay" / SESSION
OUT.mkdir(parents=True, exist_ok=True)
H = {"Authorization": "Bearer " + os.environ["UPSTOX_ANALYTICS_TOKEN"], "Accept": "application/json"}
uni = json.loads((BASE / "universe.json").read_text())

def get(url):
    for a in range(4):
        r = requests.get(url, headers=H, timeout=15)
        if r.status_code == 200:
            return ((r.json().get("data") or {}).get("candles")) or []
        if r.status_code in (429, 500, 502, 503, 504):
            time.sleep(1.5 * 2 ** a); continue
        raise RuntimeError(f"HTTP {r.status_code}")
    raise RuntimeError("retries exhausted")

def intraday(key, unit="minutes", iv=1):
    return get(f"https://api.upstox.com/v3/historical-candle/intraday/{quote(key, safe='')}/{unit}/{iv}")

def daily(key, to_d, from_d):
    return get(f"https://api.upstox.com/v3/historical-candle/{quote(key, safe='')}/days/1/{to_d}/{from_d}")

data = {"session": SESSION, "prev_session": PREV, "cash": {}, "fut": {}, "index": {}, "prev_fut_oi": {}, "prev_index_close": {}}
errs = []
for i, rec in enumerate(uni["instruments"], 1):
    s = rec["symbol"]
    try:
        data["cash"][s] = intraday(rec["cash_key"])
    except Exception as e:
        errs.append((s, "cash", str(e)))
    if rec.get("fut_key"):
        try:
            data["fut"][s] = intraday(rec["fut_key"])
        except Exception as e:
            errs.append((s, "fut", str(e)))
    time.sleep(0.12)
    if i % 50 == 0:
        print("fetched", i, flush=True)
for key, name in (("NSE_INDEX|Nifty 50", "NIFTY"), ("NSE_INDEX|Nifty Bank", "BANKNIFTY")):
    data["index"][name] = intraday(key)
    d = sorted([x for x in daily(key, PREV, "2026-11-20") if x[0][:10] <= PREV], key=lambda x: x[0])
    data["prev_index_close"][name] = {"date": d[-1][0][:10], "close": d[-1][4]} if d else None
data["errors"] = errs
(OUT / "candles_1m.json").write_text(json.dumps(data, separators=(",", ":")))
print("done errors", len(errs), "cash", len(data["cash"]), "fut", len(data["fut"]))
