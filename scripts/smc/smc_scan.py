#!/usr/bin/env python3
"""SMC long-setup scanner for NSE F&O stocks (Dalal Street Desk).

Python port of /workspace/tradingview/smc_khilan_v3.pine ("SMC (Khilan)",
Clean preset): swing pivots (20) + internal pivots (5), BOS / CHoCH,
bullish / bearish order blocks with mitigation, FVGs (min 0.5 ATR) with fill
tracking, liquidity sweeps of swing levels, premium / discount from the
trailing swing range. OBs are built from swing breaks only (Clean preset).

Main timeframe: daily (~2y). Confirmation: 1h (~60 days).
Data: Upstox v3 historical candles (read-only, token from
UPSTOX_ANALYTICS_TOKEN env, never printed) -> yfinance .NS fallback.

Usage:
  python scripts/smc/smc_scan.py
  python scripts/smc/smc_scan.py --symbols HINDUNILVR,INFY
  python scripts/smc/smc_scan.py --offline --outdir /tmp/smc-cache
Outputs go to --outdir (default: SMC_DATA_DIR or scripts/smc/.cache):
scan_YYYY-MM-DD.json / .txt and latest.json / latest.txt.
The raw scan is an intermediate; scripts/smc/run_smc.py adds trade-state
and publishes the app payload.
"""
from __future__ import annotations

import argparse, gzip, json, math, os, re, sys, time, datetime as dt
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd
import requests

def _default_data_dir() -> Path:
    env = os.environ.get("SMC_DATA_DIR")
    if env:
        return Path(env)
    return Path(__file__).resolve().parent / ".cache"

BASE = _default_data_dir()
DATA = BASE
LOTS_CSV_CANDIDATES: list[Path] = []
LOTS_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
INSTR_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
INSTR_LOCAL = Path(__file__).resolve().parent / ".cache" / "NSE_instruments.json.gz"
INDEX_SYMS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "NIFTYFPI", "SYMBOL"}

# ---- Pine inputs (Clean preset defaults) -----------------------------------
SWING_LEN, INT_LEN = 20, 5
OB_LOOK, FVG_MIN, MAX_TRACK = 150, 0.5, 20

# ---- Setup rules ------------------------------------------------------------
NEAR_ATR = 0.5        # price within this many ATR above zone top = candidate
WATCH_ATR = 1.0       # extended "approaching" band for Watch list
STOP_BUF_ATR = 0.25
MIN_RR = 1.2
CHOCH_FRESH = 20      # daily bars
H1_CONFIRM_BARS = 14  # ~2 sessions of 1h bars


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ============================================================================
# Data
# ============================================================================

def scrub(t: str) -> str:
    tok = os.environ.get("UPSTOX_ANALYTICS_TOKEN") or ""
    if tok:
        t = t.replace(tok, "[REDACTED]")
    return re.sub(r"(?i)(bearer\s+)?[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}", "[REDACTED]", t)


def now_ist() -> dt.datetime:
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("Asia/Kolkata"))
    except Exception:
        return dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30)))


def jsonable(x):
    """Coerce numpy/pandas scalars so bools stay bools in JSON (not 'False')."""
    if isinstance(x, dict):
        return {k: jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating,)):
        if np.isnan(x) or np.isinf(x):
            return None
        return float(x)
    if isinstance(x, (dt.datetime, dt.date, pd.Timestamp)):
        return str(x)
    return x


def session_range(d1: pd.DataFrame, h1: pd.DataFrame | None) -> tuple[float, float]:
    """Last daily high/low, widened by same-session (or later) 1h bars."""
    high = float(d1["high"].iloc[-1])
    low = float(d1["low"].iloc[-1])
    last_day = d1.index[-1].date() if hasattr(d1.index[-1], "date") else d1.index[-1]
    if h1 is not None and len(h1):
        idx = h1.index
        days = idx.date if hasattr(idx, "date") else np.array([i.date() for i in idx])
        mask = days >= last_day
        sess = h1.loc[mask]
        if len(sess):
            high = max(high, float(sess["high"].max()))
            low = min(low, float(sess["low"].min()))
    return high, low


def load_universe() -> dict[str, int | None]:
    """F&O stock symbols -> lot size for the nearest listed month."""
    txt = None
    try:
        r = requests.get(LOTS_URL, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.nseindia.com/"}, timeout=20)
        if r.status_code == 200 and "SYMBOL" in r.text[:500].upper():
            txt = r.text
            (DATA / "fo_mktlots.csv").write_text(txt)
    except Exception:
        pass
    if txt is None:
        for p in [DATA / "fo_mktlots.csv"] + LOTS_CSV_CANDIDATES:
            if p.exists():
                txt = p.read_text(); break
    if txt is None:
        raise SystemExit("No F&O lot-size list found")
    rows = [[c.strip() for c in l.split(",")] for l in txt.splitlines() if l.strip()]
    hdr = rows[0]
    out = {}
    for r in rows[1:]:
        if len(r) < 3:
            continue
        sym = r[1].upper()
        if sym in INDEX_SYMS or not sym:
            continue
        lot = None
        for v in r[2:]:
            if v.isdigit():
                lot = int(v); break
        out[r[1]] = lot
    return out


def load_instruments() -> dict[str, str]:
    raw = None
    cache = DATA / "NSE_instruments.json.gz"
    fresh = cache.exists() and (time.time() - cache.stat().st_mtime) < 86400 * 3
    if not fresh:
        try:
            r = requests.get(INSTR_URL, timeout=60)
            if r.status_code == 200:
                cache.write_bytes(r.content)
        except Exception:
            pass
    for p in (cache, INSTR_LOCAL):
        if p.exists():
            raw = p.read_bytes(); break
    if raw is None:
        return {}
    ins = json.loads(gzip.decompress(raw))
    return {i["trading_symbol"]: i["instrument_key"] for i in ins
            if i.get("segment") == "NSE_EQ" and i.get("instrument_type") == "EQ"}


class UpstoxRO:
    """Minimal read-only candle client. Token never printed."""
    def __init__(self, min_interval=0.25):
        self.ok = bool(os.environ.get("UPSTOX_ANALYTICS_TOKEN"))
        self.s = requests.Session()
        self.s.headers.update({"Accept": "application/json", "User-Agent": "Mozilla/5.0"})
        self.mi, self.last = min_interval, 0.0

    def candles(self, key: str, unit: str, interval: int, to_d: str, from_d: str) -> pd.DataFrame:
        from urllib.parse import quote
        path = f"/v3/historical-candle/{quote(key, safe='')}/{unit}/{interval}/{to_d}/{from_d}"
        for attempt in range(4):
            w = self.mi - (time.time() - self.last)
            if w > 0:
                time.sleep(w)
            r = self.s.get("https://api.upstox.com" + path, timeout=30,
                           headers={"Authorization": "Bearer " + os.environ["UPSTOX_ANALYTICS_TOKEN"]})
            self.last = time.time()
            if r.status_code == 200:
                c = ((r.json().get("data") or {}).get("candles")) or []
                return to_df(c)
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * 2 ** attempt); continue
            raise RuntimeError(f"HTTP {r.status_code}: {scrub(r.text[:200])}")
        raise RuntimeError("Upstox retries exhausted")

    def intraday(self, key: str, unit: str, interval: int) -> pd.DataFrame:
        """Today's candles. /historical-candle never includes the current session."""
        from urllib.parse import quote
        path = f"/v3/historical-candle/intraday/{quote(key, safe='')}/{unit}/{interval}"
        for attempt in range(4):
            w = self.mi - (time.time() - self.last)
            if w > 0:
                time.sleep(w)
            r = self.s.get("https://api.upstox.com" + path, timeout=30,
                           headers={"Authorization": "Bearer " + os.environ["UPSTOX_ANALYTICS_TOKEN"]})
            self.last = time.time()
            if r.status_code == 200:
                c = ((r.json().get("data") or {}).get("candles")) or []
                return to_df(c)
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * 2 ** attempt); continue
            raise RuntimeError(f"HTTP {r.status_code}: {scrub(r.text[:200])}")
        raise RuntimeError("Upstox retries exhausted")


def to_df(c):
    if not c:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = pd.DataFrame([x[:6] for x in c], columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
    return df.set_index("ts").sort_index().astype(float)


SESSION_END = dt.time(15, 30)


def closed_1h(df: pd.DataFrame, now: dt.datetime | None = None) -> pd.DataFrame:
    """Drop the 1h bar that is still forming. Index is naive IST bar-open time.

    NSE 1h bars open at 9:15, 10:15 ... 15:15; the last one ends at the 15:30 close.
    """
    if df is None or df.empty:
        return df
    now = (now or now_ist()).replace(tzinfo=None)
    keep = []
    for ts in df.index:
        end = ts + pd.Timedelta(hours=1)
        close_at = pd.Timestamp.combine(ts.date(), SESSION_END)
        keep.append(min(end, close_at) <= now)
    return df.loc[keep]


def merge_bars(hist: pd.DataFrame, live: pd.DataFrame | None) -> pd.DataFrame:
    """Append today's bars to history; a timestamp in both keeps the live bar."""
    if live is None or live.empty:
        return hist
    if hist is None or hist.empty:
        return live
    out = pd.concat([hist, live])
    return out[~out.index.duplicated(keep="last")].sort_index()


def yf_bars(sym: str, tf: str) -> pd.DataFrame:
    import yfinance as yf
    t = sym.replace("&", "%26") + ".NS"
    if tf == "1d":
        d = yf.download(t, period="2y", interval="1d", progress=False, auto_adjust=False)
    else:
        d = yf.download(t, period="60d", interval="60m", progress=False, auto_adjust=False)
    if d is None or d.empty:
        return pd.DataFrame()
    if isinstance(d.columns, pd.MultiIndex):
        d.columns = d.columns.get_level_values(0)
    d = d.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
    idx = d.index
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_convert("Asia/Kolkata").tz_localize(None)
    d.index = idx
    return d.astype(float)


def get_bars(sym, key, up: UpstoxRO | None, to_d: dt.date, offline: bool):
    out, src = {}, {}
    for tf in ("1d", "1h"):
        f = DATA / f"{sym}_{tf}.pkl"
        df = None
        # Today's 1h bars change every hour, so a same-day cache would freeze them.
        live_1h = tf == "1h" and not offline and to_d == now_ist().date()
        same_day = f.exists() and dt.date.fromtimestamp(f.stat().st_mtime) == now_ist().date()
        if f.exists() and (offline or (same_day and not live_1h)):
            df = pd.read_pickle(f); src[tf] = "cache"
        if df is None and not offline:
            if up and up.ok and key:
                try:
                    if tf == "1d":
                        df = up.candles(key, "days", 1, to_d.isoformat(), (to_d - dt.timedelta(days=740)).isoformat())
                    else:
                        df = up.candles(key, "hours", 1, to_d.isoformat(), (to_d - dt.timedelta(days=88)).isoformat())
                        if live_1h:
                            try:
                                df = merge_bars(df, closed_1h(up.intraday(key, "hours", 1)))
                            except Exception as e:
                                log(sym, tf, "upstox intraday err", scrub(str(e))[:120])
                    src[tf] = "upstox"
                except Exception as e:
                    log(sym, tf, "upstox err", scrub(str(e))[:120]); df = None
            if df is None or df.empty:
                try:
                    df = yf_bars(sym, tf); src[tf] = "yfinance"
                except Exception as e:
                    log(sym, tf, "yf err", str(e)[:120]); df = pd.DataFrame()
            if df is not None and not df.empty:
                df.to_pickle(f)
        out[tf] = df if df is not None else pd.DataFrame()
    return out, src


# ============================================================================
# SMC engine (port of smc_khilan_v3.pine)
# ============================================================================

@dataclass
class Swing:
    price: float = math.nan
    idx: int = -1
    crossed: bool = True
    swept: bool = True


@dataclass
class Zone:
    top: float
    bot: float
    t: int            # bar index of origin candle
    born: int = -1    # bar index when created
    kind: str = ""


def rma(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    out[n - 1] = np.nanmean(x[:n])
    a = 1.0 / n
    for i in range(n, len(x)):
        out[i] = a * x[i] + (1 - a) * out[i - 1]
    return out


def pivots(h: np.ndarray, l: np.ndarray, n: int):
    """ta.pivothigh/pivotlow(n, n): value reported at bar i for pivot at i-n.
    Center must be the window extreme, strictly beyond the left side and >=/<=
    the right side (TradingView tie handling)."""
    N = len(h)
    ph = np.full(N, np.nan); pl = np.full(N, np.nan)
    for i in range(2 * n, N):
        c = i - n
        hc, lc = h[c], l[c]
        if hc > h[c - n:c].max() and hc >= h[c + 1:i + 1].max():
            ph[i] = hc
        if lc < l[c - n:c].min() and lc <= l[c + 1:i + 1].min():
            pl[i] = lc
    return ph, pl


def run_smc(df: pd.DataFrame) -> dict:
    o, h, l, c, v = (df[k].to_numpy(float) for k in ("open", "high", "low", "close", "volume"))
    N = len(c)
    tr = np.maximum(h - l, np.maximum(np.abs(h - np.r_[np.nan, c[:-1]]), np.abs(l - np.r_[np.nan, c[:-1]])))
    tr[0] = h[0] - l[0]
    atr = np.nan_to_num(rma(tr, 14))
    phS, plS = pivots(h, l, SWING_LEN)
    phI, plI = pivots(h, l, INT_LEN)

    swHi, swLo, inHi, inLo = Swing(), Swing(), Swing(), Swing()
    swTrend = inTrend = 0
    bullOBs, bearOBs, bullFVGs, bearFVGs = [], [], [], []
    trTop = trBot = math.nan
    events = []          # dicts: i, type, dir, level, from_i
    swing_highs = []     # (pivot bar, price) for targets
    swing_lows = []
    int_highs = []      # internal pivot highs (len 5)

    def check_break(s: Swing, up: bool, trend: int, i: int) -> int:
        if not math.isnan(s.price) and not s.crossed:
            if (c[i] > s.price) if up else (c[i] < s.price):
                s.crossed = True
                return (2 if trend == -1 else 1) if up else (2 if trend == 1 else 1)
        return 0

    def find_ob(bull: bool, from_idx: int, i: int):
        span = 0 if from_idx < 0 else min(i - from_idx, OB_LOOK)
        best = None
        for k in range(1, span + 1):
            j = i - k
            opp = c[j] < o[j] if bull else c[j] > o[j]
            if opp:
                if best is None or (l[j] < l[best] if bull else h[j] > h[best]):
                    best = j
        return best

    def add_zone(arr, top, bot, t, i, kind):
        for z in reversed(arr):
            overlap = top >= z.bot and bot <= z.top
            uh = max(z.top, top) - min(z.bot, bot)
            if overlap and uh <= max(atr[i] * 3.0, 0.05):
                z.top, z.bot, z.t = max(z.top, top), min(z.bot, bot), min(z.t, t)
                return
        arr.append(Zone(top, bot, t, i, kind))
        if len(arr) > MAX_TRACK:
            arr.pop(0)

    taps = []
    for i in range(N):
        if not math.isnan(phS[i]):
            swHi = Swing(phS[i], i - SWING_LEN, False, False); swing_highs.append((i - SWING_LEN, phS[i]))
        if not math.isnan(plS[i]):
            swLo = Swing(plS[i], i - SWING_LEN, False, False); swing_lows.append((i - SWING_LEN, plS[i]))
        if not math.isnan(phI[i]):
            inHi = Swing(phI[i], i - INT_LEN, False, False); int_highs.append((i - INT_LEN, phI[i]))
        if not math.isnan(plI[i]):
            inLo = Swing(plI[i], i - INT_LEN, False, False)
        # trailing range
        if not math.isnan(phS[i]):
            trTop = phS[i]
        if not math.isnan(plS[i]):
            trBot = plS[i]
        trTop = math.nan if math.isnan(trTop) else max(trTop, h[i])
        trBot = math.nan if math.isnan(trBot) else min(trBot, l[i])
        # OB upkeep
        for arr, bull in ((bullOBs, True), (bearOBs, False)):
            for z in list(reversed(arr)):
                gone = c[i] < z.bot if bull else c[i] > z.top
                if gone:
                    arr.remove(z)
                elif i > 0 and (l[i] <= z.top and l[i - 1] > z.top if bull else h[i] >= z.bot and h[i - 1] < z.bot):
                    taps.append((i, "bull" if bull else "bear", z.top, z.bot))
        # FVG upkeep
        for z in list(reversed(bullFVGs)):
            if l[i] <= z.bot:
                bullFVGs.remove(z)
            elif l[i] < z.top:
                z.top = l[i]
        for z in list(reversed(bearFVGs)):
            if h[i] >= z.top:
                bearFVGs.remove(z)
            elif h[i] > z.bot:
                z.bot = h[i]
        # sweeps (swing levels)
        if not math.isnan(swHi.price) and not swHi.crossed and not swHi.swept and h[i] > swHi.price and c[i] < swHi.price:
            swHi.swept = True; events.append(dict(i=i, type="Sweep", dir=-1, level=swHi.price, from_i=swHi.idx, lvl="swing"))
        if not math.isnan(swLo.price) and not swLo.crossed and not swLo.swept and l[i] < swLo.price and c[i] > swLo.price:
            swLo.swept = True; events.append(dict(i=i, type="Sweep", dir=1, level=swLo.price, from_i=swLo.idx, lvl="swing"))
        # structure
        swHiIdx, swLoIdx = swHi.idx, swLo.idx
        inHiPx, inLoPx = inHi.price, inLo.price
        eSU = check_break(swHi, True, swTrend, i)
        eSD = check_break(swLo, False, swTrend, i)
        eIU = check_break(inHi, True, inTrend, i)
        eID = check_break(inLo, False, inTrend, i)
        if eSU:
            swTrend = 1
            events.append(dict(i=i, type="CHoCH" if eSU == 2 else "BOS", dir=1, level=swHi.price, from_i=swHiIdx, lvl="swing"))
            j = find_ob(True, swHiIdx, i)
            if j is not None:
                add_zone(bullOBs, h[j], l[j], j, i, "OB")
        if eSD:
            swTrend = -1
            events.append(dict(i=i, type="CHoCH" if eSD == 2 else "BOS", dir=-1, level=swLo.price, from_i=swLoIdx, lvl="swing"))
            j = find_ob(False, swLoIdx, i)
            if j is not None:
                add_zone(bearOBs, h[j], l[j], j, i, "OB")
        dupU = eSU > 0 and inHiPx == swHi.price
        dupD = eSD > 0 and inLoPx == swLo.price
        if eIU:
            inTrend = 1
            if not dupU:
                events.append(dict(i=i, type="CHoCH" if eIU == 2 else "BOS", dir=1, level=inHiPx, from_i=inHi.idx, lvl="internal"))
        if eID:
            inTrend = -1
            if not dupD:
                events.append(dict(i=i, type="CHoCH" if eID == 2 else "BOS", dir=-1, level=inLoPx, from_i=inLo.idx, lvl="internal"))
        # FVGs
        if i >= 2:
            if l[i] > h[i - 2] and (l[i] - h[i - 2]) >= atr[i] * FVG_MIN and c[i - 1] > h[i - 2]:
                add_zone(bullFVGs, l[i], h[i - 2], i - 1, i, "FVG")
            if h[i] < l[i - 2] and (l[i - 2] - h[i]) >= atr[i] * FVG_MIN and c[i - 1] < l[i - 2]:
                add_zone(bearFVGs, l[i - 2], h[i], i - 1, i, "FVG")

    rng = trTop - trBot
    eq = (trTop + trBot) / 2
    pd_zone = "-" if not (rng > 0) else ("Premium" if c[-1] > eq + rng * 0.05 else "Discount" if c[-1] < eq - rng * 0.05 else "EQ")
    return dict(N=N, atr=atr, swTrend=swTrend, inTrend=inTrend, bullOBs=bullOBs, bearOBs=bearOBs,
                bullFVGs=bullFVGs, bearFVGs=bearFVGs, trTop=trTop, trBot=trBot, eq=eq, pd=pd_zone,
                events=events, taps=taps, swHi=swHi, swLo=swLo, swing_highs=swing_highs, swing_lows=swing_lows, int_highs=int_highs)


# ============================================================================
# Setup logic
# ============================================================================

def r2(x):
    return None if x is None or (isinstance(x, float) and math.isnan(x)) else round(float(x), 2)


def evaluate(sym: str, d1: pd.DataFrame, h1: pd.DataFrame, lot: int | None, asof: pd.Timestamp):
    if d1 is None or len(d1) < 120:
        return None, "insufficient daily data"
    if d1.index[-1].normalize() != asof:
        return None, f"stale daily data (last {d1.index[-1].date()})"
    S = run_smc(d1)
    dates = d1.index
    c = d1["close"].to_numpy(); lo = d1["low"].to_numpy(); hi = d1["high"].to_numpy(); vol = d1["volume"].to_numpy()
    N, atr, close = S["N"], S["atr"][-1], c[-1]
    ds = lambda i: str(dates[i].date())

    ev = S["events"]
    bull_chochs = [e for e in ev if e["type"] == "CHoCH" and e["dir"] == 1]
    fresh_sw_choch = [e for e in bull_chochs if e["lvl"] == "swing" and e["i"] >= N - CHOCH_FRESH]
    fresh_in_choch = [e for e in bull_chochs if e["lvl"] == "internal" and e["i"] >= N - CHOCH_FRESH]
    trend_ok = S["swTrend"] == 1 or fresh_sw_choch or (fresh_in_choch and S["inTrend"] == 1)
    if not trend_ok:
        return None, "trend not bullish"
    if S["pd"] not in ("Discount", "EQ"):
        return None, f"price in {S['pd']}"

    # candidate zones near price
    cands = []
    for z in S["bullOBs"] + S["bullFVGs"]:
        if z.bot <= close <= z.top + WATCH_ATR * atr or (close > z.top and close - z.top <= WATCH_ATR * atr):
            if close < z.bot:
                continue
            dist = max(close - z.top, 0.0) / atr if atr > 0 else 99
            cands.append((dist, z))
    if not cands:
        return None, "no bull OB/FVG at price"
    cands.sort(key=lambda t: (t[0], 0 if t[1].kind == "OB" else 1, -t[1].top))
    dist, z = cands[0]
    # confluence: OB and FVG overlapping
    conf = [q for q in S["bullOBs"] + S["bullFVGs"] if q is not z and q.kind != z.kind and q.top >= z.bot and q.bot <= z.top]
    ob = z if z.kind == "OB" else (next((q for q in conf if q.kind == "OB"), None))
    # stop below the OB low if there is one under/at this zone, else below zone
    stop_base = min(z.bot, ob.bot) if ob is not None and ob.bot >= z.bot - 1.5 * atr else z.bot
    stop = stop_base - STOP_BUF_ATR * atr
    in_zone = bool(z.bot <= close <= z.top)
    entry = close if in_zone else z.top
    risk = entry - stop
    if risk <= 0:
        return None, "bad risk"

    # targets
    above_ob = sorted([b for b in S["bearOBs"] if b.bot > entry], key=lambda b: b.bot)
    sh_above = sorted({round(p, 2) for (_, p) in S["swing_highs"] if p > entry * 1.002})
    last_sh = S["swHi"].price if not math.isnan(S["swHi"].price) and S["swHi"].price > entry else None
    t1_c = []
    if above_ob:
        t1_c.append((above_ob[0].bot, f"bear OB bottom ({r2(above_ob[0].bot)}-{r2(above_ob[0].top)})"))
    if last_sh:
        t1_c.append((last_sh, "last swing high"))
    bfvg = sorted([b for b in S["bearFVGs"] if b.bot > entry * 1.002], key=lambda b: b.bot)
    if bfvg:
        t1_c.append((bfvg[0].bot, f"bear FVG bottom ({r2(bfvg[0].bot)}-{r2(bfvg[0].top)})"))
    ih = [p for (k, p) in S["int_highs"] if k >= N - 60 and p > entry * 1.002]
    if ih:
        t1_c.append((min(ih), "recent internal swing high"))
    if not t1_c and sh_above:
        t1_c.append((sh_above[0], "prior swing high"))
    if not t1_c and S["trTop"] > entry:
        t1_c.append((S["trTop"], "swing range high"))
    if not t1_c:
        return None, "no target above"
    t1, t1_why = min(t1_c, key=lambda t: t[0])
    nxt = [p for p in sh_above if p > t1 * 1.005]
    if nxt:
        t2, t2_why = nxt[0], "next swing high"
    elif S["trTop"] > t1 * 1.005:
        t2, t2_why = S["trTop"], "swing range high"
    else:
        t2, t2_why = t1 + (t1 - entry), "measured move (no higher swing high in 2y)"
    if t1 <= close + 0.25 * atr:
        return None, f"T1 {t1:.2f} is at/below current price (no room from here)"
    rr1 = (t1 - entry) / risk
    rr2 = (t2 - entry) / risk
    near_bear = above_ob[0] if above_ob else None
    if rr1 < MIN_RR:
        return None, f"RR to T1 {rr1:.2f} < {MIN_RR}" + (" (bear OB overhead)" if near_bear is not None and abs(near_bear.bot - t1) < 1e-9 else "")

    # context: last bullish CHoCH and a sweep of lows before it
    last_choch = bull_chochs[-1] if bull_chochs else None
    last_sw_choch = next((e for e in reversed(bull_chochs) if e["lvl"] == "swing"), None)
    ref = last_sw_choch or last_choch
    sweep = None
    if ref:
        sw = [e for e in ev if e["type"] == "Sweep" and e["dir"] == 1 and ref["i"] - 40 <= e["i"] <= ref["i"]]
        sweep = sw[-1] if sw else None
    recent_sweep = [e for e in ev if e["type"] == "Sweep" and e["dir"] == 1 and e["i"] >= N - 15]
    last_bull_bos = next((e for e in reversed(ev) if e["type"] == "BOS" and e["dir"] == 1 and e["lvl"] == "swing"), None)

    # volume on the zone-creating break bar vs 20d avg
    born = z.born if z.born >= 0 else N - 1
    v20 = np.nanmean(vol[max(0, born - 20):born]) if born > 5 else np.nan
    vol_ratio = float(vol[born] / v20) if v20 and v20 > 0 else None
    v_recent = float(np.nanmean(vol[-5:]) / np.nanmean(vol[-50:-5])) if N > 55 else None

    # 1h confirmation
    h1info = {"ok": False}
    if h1 is not None and len(h1) > 60:
        H = run_smc(h1)
        hN = H["N"]; hl = h1["low"].to_numpy(); hc = h1["close"].to_numpy()
        hd = h1.index
        touched = [k for k in range(max(0, hN - 35), hN) if hl[k] <= z.top + 0.1 * atr]
        conf_ev = [e for e in H["events"] if e["dir"] == 1 and e["type"] in ("CHoCH", "BOS") and e["i"] >= hN - H1_CONFIRM_BARS]
        if touched:
            conf_ev = [e for e in conf_ev if e["i"] >= touched[0]]
        bear_after = [e for e in H["events"] if e["dir"] == -1 and e["type"] in ("CHoCH", "BOS") and conf_ev and e["i"] > conf_ev[-1]["i"]]
        h1info = dict(ok=bool(touched and conf_ev and not bear_after and H["inTrend"] == 1),
                      touched_zone=bool(touched), int_trend=H["inTrend"], sw_trend=H["swTrend"],
                      last_bars=str(hd[-1]),
                      events=[f"{e['lvl']} {e['type']} @{r2(e['level'])} {hd[e['i']].strftime('%d-%b %H:%M')}" for e in conf_ev[-3:]],
                      bear_after=[f"{e['lvl']} {e['type']} @{r2(e['level'])} {hd[e['i']].strftime('%d-%b %H:%M')}" for e in bear_after[-2:]])

    tapped = bool((lo[-3:] <= z.top).any()) and dist <= NEAR_ATR
    status = "Ready now" if ((in_zone or tapped) and h1info.get("ok")) else ("Watch" if dist <= NEAR_ATR or in_zone else "Watch (approaching)")

    score = 0.0
    score += 3 if in_zone else (2 if tapped else 1.5 if dist <= NEAR_ATR else 0.5)
    score += 3 if h1info.get("ok") else (1 if h1info.get("int_trend") == 1 else 0)
    score += 2 if fresh_sw_choch else (1 if fresh_in_choch else 0)
    score += 1 if S["swTrend"] == 1 else 0
    score += 2 if sweep else 0
    score += 1 if recent_sweep else 0
    score += 1 if conf else 0
    score += 1 if S["pd"] == "Discount" else 0
    score += 1 if (vol_ratio or 0) >= 1.3 else 0
    score += min(rr1, 3.0)
    score += 0.5 if z.kind == "OB" else 0

    why = []
    if fresh_in_choch and not fresh_sw_choch:
        e = fresh_in_choch[-1]
        why.append(f"Fresh daily internal CHoCH above {r2(e['level'])} on {ds(e['i'])}")
    if fresh_sw_choch:
        e = fresh_sw_choch[-1]
        why.append(f"Fresh daily swing CHoCH above {r2(e['level'])} on {ds(e['i'])}")
    if sweep:
        why.append(f"Sweep of lows {r2(sweep['level'])} on {ds(sweep['i'])}")
    if ref and not (fresh_sw_choch and ref is fresh_sw_choch[-1]):
        why.append(f"Bullish {ref['lvl']} CHoCH above {r2(ref['level'])} on {ds(ref['i'])}")
    if last_bull_bos and (not ref or last_bull_bos["i"] > ref["i"]):
        why.append(f"Bullish BOS above {r2(last_bull_bos['level'])} on {ds(last_bull_bos['i'])}")
    why.append(f"{'Unmitigated bull OB' if z.kind == 'OB' else 'Unfilled bull FVG'} {r2(z.bot)}-{r2(z.top)} (candle {ds(z.t)}, formed {ds(born)})")
    for q in conf:
        why.append(f"Confluence {q.kind} {r2(q.bot)}-{r2(q.top)} ({ds(q.t)})")
    if recent_sweep:
        why.append(f"Recent sweep of lows {r2(recent_sweep[-1]['level'])} on {ds(recent_sweep[-1]['i'])}")

    notional = close * lot if lot else None
    sess_high, sess_low = session_range(d1, h1)
    return dict(
        symbol=sym, timeframe="1D (1h confirm)", status=status, score=round(score, 2),
        close=r2(close), date=ds(N - 1), atr=r2(atr), atr_pct=r2(atr / close * 100),
        swing_trend={1: "Bullish", -1: "Bearish", 0: "-"}[S["swTrend"]], internal_trend={1: "Bullish", -1: "Bearish", 0: "-"}[S["inTrend"]],
        pd_zone=S["pd"], range_low=r2(S["trBot"]), range_high=r2(S["trTop"]), equilibrium=r2(S["eq"]),
        zone_type=z.kind, zone_low=r2(z.bot), zone_high=r2(z.top), zone_born=ds(born),
        dist_atr=r2(dist), in_zone=bool(in_zone),
        entry_ref=r2(entry), trigger=r2(z.top), stop=r2(stop), risk_pct=r2(risk / entry * 100),
        t1=r2(t1), t1_basis=t1_why, t2=r2(t2), t2_basis=t2_why, rr_t1=r2(rr1), rr_t2=r2(rr2),
        nearest_bear_ob=[r2(near_bear.bot), r2(near_bear.top)] if near_bear is not None else None,
        tapped_zone_3d=bool(tapped), sweep_before_choch=bool(sweep), fresh_daily_choch=bool(fresh_sw_choch or fresh_in_choch),
        vol_ratio_break=r2(vol_ratio) if vol_ratio else None, vol_5d_vs_45d=r2(v_recent) if v_recent else None,
        bar_high=r2(sess_high), bar_low=r2(sess_low),
        h1=jsonable(h1info), why=why, lot=lot,
        lot_notional=r2(notional), risk_per_lot=r2(risk * lot) if lot else None,
    ), None


def fmt_px(x):
    return "-" if x is None else (f"{x:,.0f}" if x >= 1000 else f"{x:,.1f}" if x >= 100 else f"{x:,.2f}")


def summary_text(res, asof, n_scanned, n_fail):
    ready = [r for r in res if r["status"] == "Ready now"][:5]
    watch = sorted([r for r in res if r["status"] != "Ready now"], key=lambda r: -r["score"])[:5]
    L = [f"SMC long scan - F&O stocks - data as of {asof} close", f"Scanned {n_scanned}, {len(res)} qualified ({n_fail} no data)", ""]
    for title, grp in (("READY NOW (in zone + 1h confirm)", ready), ("WATCH (wait for 1h green CHoCH in zone)", watch)):
        L.append(f"*{title}*")
        if not grp:
            L.append("  none"); L.append("")
        for r in grp:
            tag = " (approaching)" if r["status"] == "Watch (approaching)" else ""
            h1 = "1h confirmed" if r["h1"].get("ok") else "1h not yet"
            L.append(f"{r['symbol']}{tag} @ {fmt_px(r['close'])} | score {r['score']} | {r['pd_zone']} | daily swing {r['swing_trend']}, internal {r['internal_trend']} | {h1}")
            L.append(f"  Zone ({r['zone_type']}): {fmt_px(r['zone_low'])}-{fmt_px(r['zone_high'])}")
            L.append(f"  SL {fmt_px(r['stop'])} ({r['risk_pct']}%)")
            L.append(f"  T1 {fmt_px(r['t1'])} ({r['rr_t1']}R) | T2 {fmt_px(r['t2'])} ({r['rr_t2']}R)")
            if r["lot"]:
                L.append(f"  Lot {r['lot']} | risk/lot Rs {r['risk_per_lot']:,.0f}")
            L.append("  " + "; ".join(r["why"][:3]))
            if r["h1"].get("events"):
                L.append("  1h: " + ", ".join(r["h1"]["events"]))
            L.append("")
    L.append("Not advice. Enter only after the 1h candle closes with a green CHoCH/BOS inside the zone.")
    return "\n".join(L)


def configure_dirs(outdir: str | Path | None = None):
    """Point the module-level cache directory at outdir (or the default)."""
    global BASE, DATA
    BASE = Path(outdir) if outdir else _default_data_dir()
    DATA = BASE
    DATA.mkdir(parents=True, exist_ok=True)
    return BASE


def collect_prices(bars: dict) -> dict:
    out = {}
    for s, b in bars.items():
        d1 = b.get("1d") if b else None
        h1 = b.get("1h") if b else None
        if d1 is None or d1 is not None and getattr(d1, "empty", True):
            continue
        sh, sl = session_range(d1, h1)
        close, day = float(d1["close"].iloc[-1]), d1.index[-1].date()
        # Intraday runs: the daily series stops at the last full session, so the
        # live price is the latest closed 1h bar after it.
        if h1 is not None and len(h1) and h1.index[-1].date() > day:
            close, day = float(h1["close"].iloc[-1]), h1.index[-1].date()
        out[s] = {
            "close": r2(close),
            "high": r2(sh),
            "low": r2(sl),
            "date": str(day),
        }
    return out


def run_scan(symbols: str = "", offline: bool = False, asof: str = "", outdir: str | Path | None = None,
             write_files: bool = True) -> dict:
    configure_dirs(outdir)
    t0 = time.time()
    uni = load_universe()
    if symbols:
        want = [s.strip().upper() for s in symbols.split(",") if s.strip()]
        uni = {s: uni.get(s) for s in want}
    keys = load_instruments()
    up = UpstoxRO() if not offline else None
    to_d = dt.date.fromisoformat(asof) if asof else now_ist().date()
    bars, srcs = {}, {}
    for n, s in enumerate(uni, 1):
        b, src = get_bars(s, keys.get(s), up, to_d, offline)
        bars[s], srcs[s] = b, src
        if n % 25 == 0:
            log(f"fetched {n}/{len(uni)} ({time.time() - t0:.0f}s)")
    lasts = [b["1d"].index[-1].normalize() for b in bars.values() if b["1d"] is not None and len(b["1d"])]
    asof_ts = pd.Series(lasts).mode().max() if lasts else pd.Timestamp(to_d)
    res, rej = [], {}
    nofail = 0
    for s, b in bars.items():
        if b["1d"] is None or b["1d"].empty:
            nofail += 1; rej[s] = "no data"; continue
        try:
            r, why = evaluate(s, b["1d"], b["1h"], uni.get(s), asof_ts)
        except Exception as e:
            r, why = None, f"error {type(e).__name__}: {e}"
        if r:
            r["data_source"] = srcs[s]; res.append(r)
        else:
            rej[s] = why
    order = {"Ready now": 0, "Watch": 1, "Watch (approaching)": 2}
    res.sort(key=lambda r: (order.get(r["status"], 9), -r["score"]))
    day = str(asof_ts.date())
    out = dict(
        asof=day,
        generated=now_ist().isoformat(timespec="seconds"),
        universe=len(uni),
        qualified=len(res),
        runtime_s=round(time.time() - t0, 1),
        rules=dict(swing_len=SWING_LEN, int_len=INT_LEN, fvg_min_atr=FVG_MIN, near_atr=NEAR_ATR,
                   watch_atr=WATCH_ATR, stop_buf_atr=STOP_BUF_ATR, min_rr=MIN_RR),
        setups=res,
        rejected={k: v for k, v in rej.items()},
        prices=collect_prices(bars),
        sources={k: sum(1 for v in srcs.values() if v.get("1d") == k) for k in ("upstox", "yfinance", "cache")},
    )
    out = jsonable(out)
    if write_files:
        jp = DATA / f"scan_{day}.json"; tp = DATA / f"scan_{day}.txt"
        jp.write_text(json.dumps(out, indent=1))
        txt = summary_text(res, day, len(uni), nofail)
        tp.write_text(txt)
        (DATA / "latest.json").write_text(jp.read_text()); (DATA / "latest.txt").write_text(txt)
        print(txt)
        log(f"done in {time.time() - t0:.0f}s -> {jp}")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", default="")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--asof", default="", help="YYYY-MM-DD upper date for data (default today)")
    ap.add_argument("--outdir", default="", help="Cache and raw-scan output directory")
    a = ap.parse_args()
    run_scan(symbols=a.symbols, offline=a.offline, asof=a.asof, outdir=a.outdir or None)


if __name__ == "__main__":
    main()
