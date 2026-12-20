#!/usr/bin/env python3
"""Data layer for the MCX GOLDM/SILVERM T2-B1 paper trader.

- Contract master: Upstox public MCX instrument file (live contracts) + seed manifest (expired contracts).
- 15m bars: seed history (same Upstox data the backtest used, verified identical) extended with
  Upstox v3 historical 15m candles (+ v3 intraday 15m for the running session). Read-only GETs.
- Builds the same ratio back-adjusted stitched daily series, EMA20/EMA50, ATR14 and active-contract
  roll (ROLL_DAYS=4) as /workspace/quantlab/mcx_intraday/engine.py.

Never prints or stores the Upstox token.
"""
from __future__ import annotations

import datetime as dt
import gzip
import io
import json
import os
import sys
import time
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd
import requests

HERE = Path(__file__).resolve().parent
SEED = HERE / "seed"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
ROLL_DAYS = 4
SPEC = {  # identical to engine.SPEC
    "GOLDM": dict(mult=10, tick=1.0, margin=0.1152),
    "SILVERM": dict(mult=5, tick=1.0, margin=0.2266),
}
MASTER_URL = "https://assets.upstox.com/market-quote/instruments/exchange/MCX.json.gz"
MASTER_CACHE = HERE / "cache" / "MCX_master.json.gz"
BASE = "https://api.upstox.com"


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def scrub(text: str) -> str:
    tok = os.environ.get("UPSTOX_ANALYTICS_TOKEN") or ""
    text = str(text)
    return text.replace(tok, "[REDACTED]") if tok else text


class FeedError(RuntimeError):
    pass


# ---------------------------------------------------------------- HTTP
_session = requests.Session()
_session.headers.update({"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
_last = [0.0]


def _get(path: str, params: dict | None = None, retries: int = 4):
    if not (path.startswith("/v3/historical-candle/") or path.startswith("/v2/historical-candle/")):
        raise PermissionError("only candle data endpoints are used")
    tok = os.environ.get("UPSTOX_ANALYTICS_TOKEN")
    if not tok:
        raise FeedError("UPSTOX_ANALYTICS_TOKEN not set")
    err = None
    for a in range(retries):
        wait = 0.3 - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        try:
            r = _session.get(BASE + path, params=params, headers={"Authorization": "Bearer " + tok}, timeout=30)
            _last[0] = time.time()
            if r.status_code == 200:
                return r.json()
            err = f"HTTP {r.status_code} {path}: {scrub(r.text[:300])}"
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * 2 ** a)
                continue
            raise FeedError(err)
        except (requests.Timeout, requests.ConnectionError) as e:
            err = scrub(e)
            time.sleep(1.5 * 2 ** a)
    raise FeedError(f"failed GET {path}: {err}")


def _candles_df(candles) -> pd.DataFrame:
    if not candles:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"],
                            index=pd.DatetimeIndex([], tz=IST, name="ts"))
    df = pd.DataFrame([c[:6] for c in candles], columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert(IST)
    df = df.drop_duplicates("ts").sort_values("ts").set_index("ts")
    return df.astype(float)


def hist_15m(key: str, frm: dt.date, to: dt.date) -> pd.DataFrame:
    """v3 historical 15m candles, chunked to <= 28 days per call."""
    frames = []
    s = frm
    while s <= to:
        e = min(s + dt.timedelta(days=27), to)
        d = _get(f"/v3/historical-candle/{quote(key, safe='')}/minutes/15/{e.isoformat()}/{s.isoformat()}")
        frames.append(_candles_df(((d.get("data") or {}).get("candles")) or []))
        s = e + dt.timedelta(days=1)
    df = pd.concat(frames) if frames else _candles_df([])
    return df[~df.index.duplicated(keep="last")].sort_index()


def intraday_15m(key: str) -> pd.DataFrame:
    d = _get(f"/v3/historical-candle/intraday/{quote(key, safe='')}/minutes/15")
    return _candles_df(((d.get("data") or {}).get("candles")) or [])


# ---------------------------------------------------------------- contracts
def load_master(max_age_h: float = 12.0) -> list[dict]:
    MASTER_CACHE.parent.mkdir(parents=True, exist_ok=True)
    fresh = MASTER_CACHE.exists() and (time.time() - MASTER_CACHE.stat().st_mtime) < max_age_h * 3600
    if not fresh:
        try:
            r = requests.get(MASTER_URL, timeout=60)
            if r.status_code == 200:
                json.loads(gzip.decompress(r.content))  # validate
                MASTER_CACHE.write_bytes(r.content)
        except Exception:
            pass
    if MASTER_CACHE.exists():
        return json.loads(gzip.decompress(MASTER_CACHE.read_bytes()))
    return []


def contracts(name: str) -> pd.DataFrame:
    """All known futures contracts for name: expiry -> instrument key (live master + seed manifest)."""
    rows = {}
    man = pd.read_csv(SEED / "seed_manifest.csv", dtype=str)
    for _, r in man[man.name == name].iterrows():
        if r.token and r.token != "NONE" and r.token == r.token:
            rows[r.expiry] = f"MCX_FO|{r.token}"
    for x in load_master():
        ts = str(x.get("trading_symbol", ""))
        if x.get("instrument_type") == "FUT" and ts.startswith(name + " "):
            e = dt.datetime.fromtimestamp(x["expiry"] / 1000, IST).date().isoformat()
            rows[e] = x["instrument_key"]
    out = pd.DataFrame({"expiry": list(rows), "key": list(rows.values())})
    out["expiry_d"] = pd.to_datetime(out.expiry).dt.date
    return out.sort_values("expiry_d").reset_index(drop=True)


# ---------------------------------------------------------------- bar store
def _cache_path(name: str, expiry: str) -> Path:
    return HERE / "cache" / f"{name}_{expiry}.csv.gz"


def load_contract_bars(name: str, expiry: str) -> pd.DataFrame:
    frames = []
    for p in (SEED / f"{name}_{expiry}.csv.gz", _cache_path(name, expiry)):
        if p.exists():
            df = pd.read_csv(p, index_col=0)
            df.index = pd.to_datetime(df.index, utc=True).tz_convert(IST)
            df.index.name = "ts"
            frames.append(df)
    if not frames:
        return _candles_df([])
    df = pd.concat(frames)
    return df[~df.index.duplicated(keep="last")].sort_index()


def save_contract_bars(name: str, expiry: str, new: pd.DataFrame) -> None:
    if new is None or not len(new):
        return
    p = _cache_path(name, expiry)
    p.parent.mkdir(parents=True, exist_ok=True)
    old = None
    if p.exists():
        old = pd.read_csv(p, index_col=0)
        old.index = pd.to_datetime(old.index, utc=True).tz_convert(IST)
    df = pd.concat([old, new]) if old is not None else new
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df.index.name = "ts"
    tmp = p.with_suffix(".tmp.gz")
    df.to_csv(tmp, compression="gzip")
    tmp.replace(p)


def refresh(name: str, asof: dt.datetime, log: list[str] | None = None) -> dict:
    """Fetch latest 15m bars for contracts relevant to the stitched series. Returns contracts table."""
    log = log if log is not None else []
    ct = contracts(name)
    today = asof.date()
    # relevant: contracts that expired after the seed end minus a margin, through ~13 months ahead
    rel = ct[(ct.expiry_d >= dt.date(2026, 11, 1)) & (ct.expiry_d <= today + dt.timedelta(days=400))]
    for _, r in rel.iterrows():
        if r.expiry_d < today - dt.timedelta(days=ROLL_DAYS):
            continue  # expired contracts: history comes from the seed (v3 rejects expired keys)
        have = load_contract_bars(name, r.expiry)
        start = (have.index.max().date() - dt.timedelta(days=2)) if len(have) else (r.expiry_d - dt.timedelta(days=120))
        end = min(today, r.expiry_d)
        if start > end:
            continue
        try:
            df = hist_15m(r.key, start, end)
        except FeedError as e:
            log.append(f"{name} {r.expiry}: historical fetch failed: {e}")
            continue
        if r.expiry_d >= today:
            try:
                it = intraday_15m(r.key)
                if len(it):
                    df = pd.concat([df, it])
                    df = df[~df.index.duplicated(keep="last")].sort_index()
            except FeedError as e:
                log.append(f"{name} {r.expiry}: intraday fetch failed: {e}")
        # keep only completed 15m bars
        df = df[df.index + pd.Timedelta(minutes=15) <= pd.Timestamp(asof)]
        save_contract_bars(name, r.expiry, df)
    return ct


# ---------------------------------------------------------------- series (mirrors engine.build)
def daily_of(b: pd.DataFrame) -> pd.DataFrame:
    g = b.groupby(b.index.date)
    return pd.DataFrame({"open": g.open.first(), "high": g.high.max(), "low": g.low.min(),
                         "close": g.close.last(), "n": g.size()})


def build(name: str, asof: dt.datetime) -> dict:
    ct = contracts(name)
    bars = {}
    for _, r in ct.iterrows():
        b = load_contract_bars(name, r.expiry)
        if len(b):
            b = b[b.index + pd.Timedelta(minutes=15) <= pd.Timestamp(asof)]
        if len(b):
            bars[r.expiry] = b
    exps = sorted(bars)
    alld = sorted(set(d for b in bars.values() for d in b.index.date))
    gaps = [i for i in range(1, len(alld)) if (alld[i] - alld[i - 1]).days > 10]
    if gaps:
        alld = alld[gaps[-1]:]
    act = {}
    for d in alld:
        ts = pd.Timestamp(d)
        for e in exps:
            if ts < pd.Timestamp(e) - pd.Timedelta(days=ROLL_DAYS):
                bd = bars[e][bars[e].index.date == d]
                if len(bd) >= 20:
                    act[d] = (e, bd)
                break
    dly = {e: daily_of(b) for e, b in bars.items()}
    dates = sorted(act)
    rows = [(d, act[d][0], *[dly[act[d][0]].loc[d, c] for c in ("open", "high", "low", "close")]) for d in dates]
    s = pd.DataFrame(rows, columns=["date", "exp", "open", "high", "low", "close"]).set_index("date")
    adj = np.ones(len(s))
    for i in range(len(s) - 1, 0, -1):
        e_new, e_old = s.exp.iloc[i], s.exp.iloc[i - 1]
        if e_new != e_old:
            d_prev = s.index[i - 1]
            f = dly[e_new].loc[d_prev, "close"] / dly[e_old].loc[d_prev, "close"] if d_prev in dly[e_new].index else 1.0
            adj[:i] *= f
    a = s[["open", "high", "low", "close"]].mul(adj, axis=0)
    ema20 = a.close.ewm(span=20, adjust=False).mean()
    ema50 = a.close.ewm(span=50, adjust=False).mean()
    tr = pd.concat([a.high - a.low, (a.high - a.close.shift()).abs(), (a.low - a.close.shift()).abs()], axis=1).max(axis=1)
    atrp = tr.rolling(14).mean() / a.close
    ind = pd.DataFrame(index=s.index)
    c = a.close
    ind["T2"] = np.where((ema20 > ema50) & (c > ema20), 1, np.where((ema20 < ema50) & (c < ema20), -1, 0))
    ind["atrp"] = atrp
    ind["ema20"] = ema20
    ind["ema50"] = ema50
    ind["adj_close"] = c
    ind.iloc[:50, 0] = 0
    ind_for_day = ind.shift(1)  # value on date d = computed on prior completed day
    key_of = dict(zip(ct.expiry, ct.key))
    return dict(name=name, bars=bars, act=act, dly=dly, dates=dates, ind_day=ind, ind=ind_for_day,
                stitched=s, key_of=key_of, contracts=ct)


def active_contract_for(B: dict, d: dt.date) -> str | None:
    """Active contract for a (possibly future) session date d, per engine.load roll rule."""
    if d in B["act"]:
        return B["act"][d][0]
    ts = pd.Timestamp(d)
    for _, r in B["contracts"].iterrows():
        if ts < pd.Timestamp(r.expiry) - pd.Timedelta(days=ROLL_DAYS):
            return r.expiry
    return None


def plan_for(B: dict, d: dt.date) -> dict:
    """T2-B1 plan for session d using only completed sessions before d."""
    name = B["name"]
    prior = [x for x in B["dates"] if x < d]
    out = dict(symbol=name, session=d.isoformat(), ok=False)
    if not prior:
        out["reason"] = "no prior session data"
        return out
    pdd = prior[-1]
    e_prev = B["act"][pdd][0]
    e = active_contract_for(B, d)
    out.update(prior_day=pdd.isoformat(), contract_expiry=e, instrument_key=B["key_of"].get(e))
    if e is None:
        out["reason"] = "no active contract"
        return out
    if (pd.Timestamp(d) - pd.Timestamp(pdd)).days > 5:
        out["reason"] = "prior session more than 5 calendar days ago"
        return out
    dly = B["dly"]
    # prior-day levels on the contract traded on session d (engine uses B['act'][d] contract's daily)
    if pdd not in dly.get(e, pd.DataFrame()).index:
        out["reason"] = f"prior day {pdd} missing on contract {e}"
        return out
    P = dly[e].loc[pdd]
    row = B["ind_day"].loc[pdd]  # indicators computed on the prior completed day
    tdir = row["T2"]
    tdir = 0 if (pd.isna(tdir) or pd.isna(row["atrp"])) else int(tdir)
    atr = float(row["atrp"] * P.close) if pd.notna(row["atrp"]) else float("nan")
    # ratio between stitched adjusted close and contract close is 1 on the latest segment; atrp is a % so unaffected
    out.update(ok=True, prior_contract=e_prev, prior_high=float(P.high), prior_low=float(P.low),
               prior_close=float(P.close), ema20=float(row["ema20"]), ema50=float(row["ema50"]),
               atrp=float(row["atrp"]), atr=atr, bias=tdir,
               bias_label={1: "Long", -1: "Short", 0: "No-Trade"}[tdir])
    if tdir == 1:
        out.update(trigger=float(P.high), trigger_rule="first 15m close > prior-day high",
                   stop=float(P.high) - 0.35 * atr)
    elif tdir == -1:
        out.update(trigger=float(P.low), trigger_rule="first 15m close < prior-day low",
                   stop=float(P.low) + 0.35 * atr)
    else:
        out.update(trigger=None, trigger_rule="no trade (trend filter flat)", stop=None)
    out["stop_dist_from_level"] = 0.35 * atr
    return out
