#!/usr/bin/env python3
"""Turn downloaded 1-minute candles into a compact replay file the API reads.

Output replay/<date>/replay.json:
  minutes: ["09:15", ...]           cash session minutes 09:15..15:29
  symbols: {SYM: {open, prev_close, adr, prev_oi,
                  o[], h[], l[], c[], v[],      cash 1-min bars (null if missing)
                  fc[], oi[]}}                  futures close + OI per minute
  indices: {NIFTY: {prev_close, c[]}, BANKNIFTY: {...}}
"""
import json, sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
SESSION = sys.argv[1] if len(sys.argv) > 1 else "2026-12-04"
D = BASE / "replay" / SESSION
raw = json.loads((D / "candles_1m.json").read_text())
prev_close = json.loads((D / "prev_close_cash.json").read_text())
uni = json.loads((BASE / "universe.json").read_text())
adr = json.loads((BASE / "adr.json").read_text())


def minute_of(ts: str) -> str:
    return ts[11:16]


def session_minutes():
    out = []
    h, m = 9, 15
    while (h, m) <= (15, 29):
        out.append(f"{h:02d}:{m:02d}")
        m += 1
        if m == 60:
            h, m = h + 1, 0
    return out


MIN = session_minutes()
idx = {m: i for i, m in enumerate(MIN)}


def series(candles, cols):
    arrs = {c: [None] * len(MIN) for c in cols}
    for row in sorted(candles, key=lambda x: x[0]):
        if row[0][:10] != SESSION:
            continue
        m = minute_of(row[0])
        if m not in idx:
            continue
        i = idx[m]
        for c, pos in cols.items():
            arrs[c][i] = row[pos]
    return arrs


def ffill(a):
    last = None
    out = []
    for v in a:
        if v is not None:
            last = v
        out.append(last)
    return out


symbols = {}
for rec in uni["instruments"]:
    s = rec["symbol"]
    cash = series(raw["cash"].get(s) or [], {"o": 1, "h": 2, "l": 3, "c": 4, "v": 5})
    fut = series(raw["fut"].get(s) or [], {"fc": 4, "oi": 6})
    day_open = next((v for v in cash["o"] if v is not None), None)
    a = (adr.get("adr") or {}).get(s) or {}
    f = (adr.get("fut") or {}).get(s) or {}
    symbols[s] = {
        "open": day_open,
        "prev_close": prev_close.get(s),
        "adr": a.get("adr"),
        "prev_oi": f.get("oi"),
        "o": cash["o"], "h": cash["h"], "l": cash["l"], "c": cash["c"], "v": cash["v"],
        "fc": ffill(fut["fc"]), "oi": ffill(fut["oi"]),
    }

indices = {}
for name, candles in raw["index"].items():
    s = series(candles, {"c": 4})
    pc = (raw.get("prev_index_close") or {}).get(name) or {}
    indices[name] = {"prev_close": pc.get("close"), "prev_date": pc.get("date"), "c": ffill(s["c"])}

out = {"session": SESSION, "minutes": MIN, "symbols": symbols, "indices": indices,
       "source": "Upstox v3 intraday 1-minute candles"}
(D / "replay.json").write_text(json.dumps(out, separators=(",", ":")))
print("wrote", D / "replay.json", "symbols", len(symbols), "minutes", len(MIN))
