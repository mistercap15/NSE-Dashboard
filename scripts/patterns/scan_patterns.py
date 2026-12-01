#!/usr/bin/env python3
"""Daily chart-pattern scanner for NSE F&O stocks.

Detects W / double bottom, M / double top, head & shoulders, inverse H&S,
bull/bear flag-and-pole, and cup-and-handle on daily bars (~12 months).

Reuses the SMC scanner's F&O universe and daily OHLC cache
(scripts/smc/smc_scan.py): Upstox v3 historical candles
(UPSTOX_ANALYTICS_TOKEN, never printed) with a yfinance .NS fallback.
Today's in-progress daily bar is patched from yfinance in memory only and
is never written into the shared cache. A cache file written earlier today
(for example by the SMC job in the same workflow) is reused.

Usage:
  python scripts/patterns/scan_patterns.py
  python scripts/patterns/scan_patterns.py --symbols HAVELLS,INFY
  python scripts/patterns/scan_patterns.py --offline
  python scripts/patterns/scan_patterns.py --asof 2026-11-30

Local JSON/CSV land in scripts/patterns/.cache (gitignored). Publishing is
scripts/patterns/run_patterns.py --publish.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
SMC_DIR = HERE.parent / "smc"
sys.path.insert(0, str(SMC_DIR))

import smc_scan  # noqa: E402

# In-memory today-bar patch from a single yfinance batch (never written to the cache).
YF_PATCH: dict[str, pd.DataFrame] = {}

# ---- Pattern filters (v1) -------------------------------------------------
LOOKBACK = 252            # trading days searched (~12 months)
WARMUP = 40               # extra bars for ATR / pre-window
PIVOT_ORDER = 5           # local-extrema window (bars each side)
ZZ_ATR = 1.5              # min zigzag reversal in ATRs
ZZ_PCT = 0.025            # and at least 2.5%
# W / M
DM_MIN_WIDTH, DM_MAX_WIDTH = 12, 90
DM_SIMILAR = 0.03         # bottoms/tops within 3%
DM_MIN_HEIGHT = 0.07      # neckline at least 7% from mid-base
# H&S
HS_MIN_WIDTH, HS_MAX_WIDTH = 15, 110
HS_SHOULDER = 0.08        # shoulders within 8%
HS_HEAD_MIN = 0.03        # head at least 3% above both shoulders
HS_NECK_MAX_SLOPE = 0.35  # |t2-t1| / neck mid  <= 35% (not a cliff)
# Flag
POLE_MIN_BARS, POLE_MAX_BARS = 5, 20
POLE_MIN_PCT, POLE_MIN_ATR = 0.10, 2.5
FLAG_MIN_BARS, FLAG_MAX_BARS = 5, 20
FLAG_RETRACE = (0.20, 0.58)
# Cup
CUP_MIN_WIDTH, CUP_MAX_WIDTH = 28, 110
CUP_DEPTH = (0.15, 0.45)
CUP_RIM = 0.04            # lips within 4%
HANDLE_BARS = (4, 18)
HANDLE_RETRACE = (0.08, 0.50)  # of cup depth; stay in upper half
# Staging
BO_FRESH = 5              # breakout = first close beyond neckline in last N bars
RETEST_PCT = 0.03         # back within 3% of neckline (task said ~2%; 3% + 1 ATR)
RETEST_MAX_AGE = 40       # bars since breakout to still count as a retest
FORMING_MAX_AGE = 55      # L2 / RS / handle / flag must be this recent

PUBLISH_NOTE = (
    "v1 publish filter: no forming flags; forming cups must be within 3% of the rim; "
    "forming W/M/H&S within 5% of the neckline."
)
# Daily bars. A snapshot from this morning is still usable through the session;
# after the close, staleness follows the last 15:30 IST (see app/lib/patternSetups.js).
STALE_AFTER_MIN = 480


# ============================================================================
# Data
# ============================================================================

def _ist_now() -> dt.datetime:
    """Naive Asia/Kolkata wall time. Runners are UTC; do not use datetime.now()."""
    return smc_scan.now_ist().replace(tzinfo=None)


def _session_complete(now: dt.datetime | None = None) -> bool:
    now = now or _ist_now()
    return now.hour > 15 or (now.hour == 15 and now.minute >= 45)


def prefetch_yf_recent(symbols: list[str], to_d: dt.date) -> None:
    """Batch-download the last few daily bars from yfinance to patch Upstox lag."""
    YF_PATCH.clear()
    try:
        import yfinance as yf
    except Exception as e:
        smc_scan.log("yf prefetch skip", str(e)[:80])
        return
    tickers = [s.replace("&", "%26") + ".NS" for s in symbols]
    frames = []
    for i in range(0, len(tickers), 60):
        chunk = tickers[i:i + 60]
        try:
            d = yf.download(chunk, period="10d", interval="1d", group_by="ticker",
                            progress=False, auto_adjust=False, threads=True)
        except Exception as e:
            smc_scan.log("yf prefetch chunk err", str(e)[:120])
            continue
        if d is None or d.empty:
            continue
        frames.append((chunk, d))
    # also handle single-ticker shape
    for chunk, d in frames:
        multi = isinstance(d.columns, pd.MultiIndex)
        for t in chunk:
            sym = t.replace("%26", "&")[:-3]  # strip .NS
            try:
                if multi:
                    if t not in d.columns.get_level_values(0) and t.replace("%26", "&") not in d.columns.get_level_values(0):
                        # columns may be bare symbols like HAVELLS.NS
                        key = t if t in d.columns.get_level_values(0) else None
                        if key is None:
                            for cand in d.columns.get_level_values(0).unique():
                                if str(cand).startswith(sym):
                                    key = cand
                                    break
                        if key is None:
                            continue
                    else:
                        key = t if t in d.columns.get_level_values(0) else t.replace("%26", "&")
                    sub = d[key].copy()
                else:
                    sub = d.copy()
                sub = sub.rename(columns=str.lower)
                need = [c for c in ("open", "high", "low", "close", "volume") if c in sub.columns]
                if len(need) < 4:
                    continue
                sub = sub[need].dropna(how="all")
                if sub.empty:
                    continue
                ix = sub.index
                if getattr(ix, "tz", None) is not None:
                    ix = ix.tz_convert("Asia/Kolkata").tz_localize(None)
                sub.index = ix
                YF_PATCH[sym] = sub.astype(float)
            except Exception:
                continue
    smc_scan.log(f"yf prefetch {len(YF_PATCH)}/{len(symbols)} symbols")


def _clip(df: pd.DataFrame, to_d: dt.date) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    end = pd.Timestamp(to_d) + pd.Timedelta(hours=23)
    return df.loc[df.index <= end].copy()


def _patch_today(df: pd.DataFrame, sym: str, to_d: dt.date, src: str) -> tuple[pd.DataFrame, str]:
    """Add yfinance bars newer than `df` in memory. Never written to the cache."""
    if df is None or not len(df) or df.index[-1].date() >= to_d:
        return df, src
    try:
        y = YF_PATCH.get(sym)
        if y is None or y.empty:
            y = smc_scan.yf_bars(sym, "1d")
        if y is not None and len(y):
            extra = y[y.index.date > df.index[-1].date()]
            extra = extra[extra.index.date <= to_d]
            if len(extra):
                df = pd.concat([df, extra])
                df = df[~df.index.duplicated(keep="last")].sort_index()
                src = (src or "upstox") + "+yf"
    except Exception:
        pass
    return df, src


def _load_cached(sym: str) -> pd.DataFrame:
    f = smc_scan.DATA / f"{sym}_1d.pkl"
    if not f.exists():
        return pd.DataFrame()
    try:
        return pd.read_pickle(f)
    except Exception:
        return pd.DataFrame()


def _cache_path(sym: str) -> Path:
    return smc_scan.DATA / f"{sym}_1d.pkl"


def get_daily(sym: str, key: str | None, up, to_d: dt.date,
              offline: bool) -> tuple[pd.DataFrame, str]:
    """Daily OHLC. Shared cache is only updated with completed sessions."""
    f = _cache_path(sym)
    cached = _load_cached(sym)

    today = _ist_now().date()
    last_cached = cached.index[-1].date() if len(cached) else None
    file_today = f.exists() and dt.date.fromtimestamp(f.stat().st_mtime) == today
    have_complete = last_cached is not None and (
        last_cached > to_d or (last_cached == to_d and _session_complete())
        or (last_cached == to_d and to_d < today)
    )
    # A file written earlier today (the SMC step just filled it) is enough.
    # The in-progress bar is patched afterwards and is not saved back.
    reuse = offline or (
        have_complete and last_cached is not None and last_cached >= to_d
    ) or (file_today and last_cached is not None and len(cached) >= 80 and not offline)

    df, src = None, None
    if reuse:
        df, src = _clip(cached, to_d), "cache"
    else:
        if up and up.ok and key:
            try:
                from_d = (to_d - dt.timedelta(days=430)).isoformat()
                df = up.candles(key, "days", 1, to_d.isoformat(), from_d)
                src = "upstox"
            except Exception as e:
                smc_scan.log(sym, "upstox err", smc_scan.scrub(str(e))[:120])
                df = None
        if df is None or df.empty:
            try:
                df = smc_scan.yf_bars(sym, "1d")
                src = "yfinance"
            except Exception as e:
                smc_scan.log(sym, "yf err", str(e)[:120])
                df = pd.DataFrame()
        # Persist only completed daily bars into the shared cache.
        if df is not None and not df.empty:
            save = df.copy()
            if not _session_complete() and to_d >= today:
                save = save[save.index.date < today]
            if len(save):
                try:
                    save.to_pickle(f)
                except Exception:
                    pass
        df = _clip(df if df is not None else cached, to_d)
        src = src or ("cache" if len(cached) else "none")
        if (df is None or df.empty) and len(cached):
            df, src = _clip(cached, to_d), "cache"

    if not offline:
        df, src = _patch_today(df if df is not None else pd.DataFrame(), sym, to_d, src or "cache")
        df = _clip(df, to_d)
    if df is None:
        df = pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    for c in ("open", "high", "low", "close", "volume"):
        if c in df.columns:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.dropna(subset=["open", "high", "low", "close"]), src


# ============================================================================
# Swings
# ============================================================================


def wilder_atr(high: np.ndarray, low: np.ndarray, close: np.ndarray, n: int = 14) -> np.ndarray:
    prev = np.empty_like(close)
    prev[0] = close[0]
    prev[1:] = close[:-1]
    tr = np.maximum(high - low, np.maximum(np.abs(high - prev), np.abs(low - prev)))
    atr = np.empty_like(tr, dtype=float)
    atr[:] = np.nan
    if len(tr) < n:
        atr[:] = np.nanmean(tr) if len(tr) else np.nan
        return atr
    atr[n - 1] = np.mean(tr[:n])
    a = 1.0 / n
    for i in range(n, len(tr)):
        atr[i] = a * tr[i] + (1 - a) * atr[i - 1]
    atr[: n - 1] = atr[n - 1]
    return atr


@dataclass
class Swing:
    i: int
    price: float
    kind: str          # 'H' or 'L'
    confirmed: bool = True


def find_swings(high: np.ndarray, low: np.ndarray, atr: np.ndarray,
                order: int = PIVOT_ORDER, min_atr: float = ZZ_ATR,
                min_pct: float = ZZ_PCT) -> list[Swing]:
    """Local extrema (argrelextrema-style) collapsed into an ATR zigzag."""
    n = len(high)
    cands: list[Swing] = []
    for i in range(order, n):
        right = min(order, n - 1 - i)
        if right < 2 and i != n - 1:
            continue
        left_h, left_l = high[i - order:i], low[i - order:i]
        rh = high[i + 1:i + 1 + right] if right else np.array([])
        rl = low[i + 1:i + 1 + right] if right else np.array([])
        is_h = high[i] > left_h.max() and (len(rh) == 0 or high[i] >= rh.max())
        is_l = low[i] < left_l.min() and (len(rl) == 0 or low[i] <= rl.min())
        if is_h:
            cands.append(Swing(i, float(high[i]), "H", right >= order))
        if is_l:
            cands.append(Swing(i, float(low[i]), "L", right >= order))
    cands.sort(key=lambda s: s.i)

    swings: list[Swing] = []
    for c in cands:
        if not swings:
            swings.append(c)
            continue
        prev = swings[-1]
        if c.kind == prev.kind:
            if (c.kind == "H" and c.price >= prev.price) or (c.kind == "L" and c.price <= prev.price):
                swings[-1] = c
            continue
        thr = max(min_atr * float(atr[c.i]), min_pct * c.price)
        if abs(c.price - prev.price) >= thr:
            swings.append(c)
    # Tail extreme after the last confirmed swing, if the move is big enough.
    if swings:
        last = swings[-1]
        tail_h = int(np.argmax(high[last.i:])) + last.i
        tail_l = int(np.argmin(low[last.i:])) + last.i
        if last.kind == "L" and tail_h > last.i:
            thr = max(min_atr * float(atr[tail_h]), min_pct * high[tail_h])
            if high[tail_h] - last.price >= thr:
                swings.append(Swing(tail_h, float(high[tail_h]), "H", tail_h < n - 2))
        elif last.kind == "H" and tail_l > last.i:
            thr = max(min_atr * float(atr[tail_l]), min_pct * low[tail_l])
            if last.price - low[tail_l] >= thr:
                swings.append(Swing(tail_l, float(low[tail_l]), "L", tail_l < n - 2))
    return swings


def _d(idx: pd.DatetimeIndex, i: int) -> str:
    return pd.Timestamp(idx[i]).strftime("%Y-%m-%d")


def _r(x: float, nd: int = 2) -> float:
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None  # type: ignore
    return round(float(x), nd if abs(float(x)) >= 10 else 3)


# ============================================================================
# Hits
# ============================================================================

def reward_risk(direction: str, last_close, target, invalidation):
    """Reward:risk from last_close to target versus invalidation. None if risk is not positive."""
    if last_close is None or target is None or invalidation is None:
        return None
    if direction == "long":
        risk = last_close - invalidation
        reward = target - last_close
    elif direction == "short":
        risk = invalidation - last_close
        reward = last_close - target
    else:
        return None
    if risk <= 0:
        return None
    return round(reward / risk, 2)


@dataclass
class Hit:
    symbol: str
    pattern: str
    direction: str
    stage: str
    neckline: float
    target: float
    invalidation: float
    last_close: float
    start: str
    end: str
    quality: float
    notes: str = ""
    breakout_date: str | None = None
    data_source: str = ""
    points: dict = field(default_factory=dict)

    def row(self) -> dict:
        neckline = _r(self.neckline)
        target = _r(self.target)
        invalidation = _r(self.invalidation)
        last_close = _r(self.last_close)
        d = {k: getattr(self, k) for k in
             ("symbol", "pattern", "direction", "stage", "neckline", "target",
              "invalidation", "last_close", "start", "end", "quality",
              "notes", "breakout_date", "data_source")}
        d["neckline"] = neckline
        d["target"] = target
        d["invalidation"] = invalidation
        d["last_close"] = last_close
        d["rr"] = reward_risk(self.direction, last_close, target, invalidation)
        d["quality"] = _r(self.quality, 1)
        order = ("symbol", "pattern", "direction", "stage", "neckline", "target",
                 "invalidation", "last_close", "rr", "start", "end", "quality",
                 "notes", "breakout_date", "data_source")
        return {k: d[k] for k in order}


def _stage_double(close: np.ndarray, j: int, neck: float, inv: float,
                  direction: str, atr_n: float, target: float | None = None
                  ) -> tuple[str | None, int | None]:
    """Return (stage, breakout_index) or (None, _) if not actionable."""
    n = len(close)
    after = np.arange(j + 1, n)
    atr_n = float(atr_n) if atr_n and not math.isnan(float(atr_n)) else 0.0
    band = max(RETEST_PCT * neck, atr_n)
    approach = max(0.08 * neck, 2.0 * atr_n)
    if direction == "long":
        bo_hits = after[close[after] > neck] if len(after) else np.array([], dtype=int)
    else:
        bo_hits = after[close[after] < neck] if len(after) else np.array([], dtype=int)

    if len(bo_hits) == 0:
        if n - 1 - j > FORMING_MAX_AGE:
            return None, None
        if direction == "long" and not (inv < close[-1] <= neck):
            return None, None
        if direction == "short" and not (neck <= close[-1] < inv):
            return None, None
        if abs(close[-1] - neck) > approach:
            return None, None
        return "forming", None

    bo = int(bo_hits[0])
    age = n - 1 - bo
    if target is not None:
        if direction == "long" and close[-1] >= target:
            return None, bo
        if direction == "short" and close[-1] <= target:
            return None, bo

    if direction == "long":
        holding = close[-1] > inv
        at_neck = (neck - band) <= close[-1] <= (neck + 0.5 * band)
        ran = float(np.nanmax(close[bo:])) >= neck * 1.01
        still_bo = close[-1] > neck
    else:
        holding = close[-1] < inv
        at_neck = (neck - 0.5 * band) <= close[-1] <= (neck + band)
        ran = float(np.nanmin(close[bo:])) <= neck * 0.99
        still_bo = close[-1] < neck

    if not holding:
        return None, bo
    if age <= RETEST_MAX_AGE and at_neck and age > BO_FRESH and ran:
        return "retest", bo
    if age <= 12 and still_bo:
        return "breakout", bo
    return None, bo


def _quality_base(similar_pct: float, height_pct: float, width: int,
                  stage: str, ideal_width=(18, 50)) -> float:
    q = 50.0
    q += max(0.0, 20.0 * (1.0 - similar_pct / 0.03))  # tighter match is better
    q += min(15.0, 15.0 * (height_pct / 0.12))
    lo, hi = ideal_width
    if lo <= width <= hi:
        q += 10.0
    else:
        q -= min(8.0, abs(width - (lo + hi) / 2) / 20.0 * 4)
    q += {"retest": 12, "breakout": 10, "forming": 4}.get(stage, 0)
    return float(max(15.0, min(99.0, q)))


# ============================================================================
# Detectors
# ============================================================================

def detect_double(symbol: str, idx: pd.DatetimeIndex, high: np.ndarray,
                  low: np.ndarray, close: np.ndarray, atr: np.ndarray,
                  swings: list[Swing]) -> list[Hit]:
    hits: list[Hit] = []
    lows = [s for s in swings if s.kind == "L"]
    highs = [s for s in swings if s.kind == "H"]
    n = len(close)

    def consider(a: Swing, b: Swing, kind: str):
        width = b.i - a.i
        if width < DM_MIN_WIDTH or width > DM_MAX_WIDTH:
            return
        if n - 1 - b.i > max(FORMING_MAX_AGE, RETEST_MAX_AGE + 15):
            return
        mid = 0.5 * (a.price + b.price)
        similar = abs(a.price - b.price) / mid
        if similar > DM_SIMILAR:
            return
        sl = slice(a.i, b.i + 1)
        if kind == "W":
            # no close (really: no low) significantly under the two bottoms
            if low[a.i + 1:b.i].size and low[a.i + 1:b.i].min() < min(a.price, b.price) * 0.985:
                return
            neck = float(high[sl].max())
            neck_i = a.i + int(np.argmax(high[sl]))
            height = (neck - mid) / mid
            if height < DM_MIN_HEIGHT:
                return
            inv = min(a.price, b.price) - 0.15 * float(atr[b.i])
            direction, pattern = "long", "W / double bottom"
            tgt = neck + (neck - mid)
        else:
            if high[a.i + 1:b.i].size and high[a.i + 1:b.i].max() > max(a.price, b.price) * 1.015:
                return
            neck = float(low[sl].min())
            neck_i = a.i + int(np.argmin(low[sl]))
            height = (mid - neck) / mid
            if height < DM_MIN_HEIGHT:
                return
            inv = max(a.price, b.price) + 0.15 * float(atr[b.i])
            direction, pattern = "short", "M / double top"
            tgt = neck - (mid - neck)
        if tgt <= 0:
            return
        # Pattern dies if, after the second pivot, price takes out the bases.
        if kind == "W" and low[b.i + 1:].size and float(low[b.i + 1:].min()) < inv:
            return
        if kind == "M" and high[b.i + 1:].size and float(high[b.i + 1:].max()) > inv:
            return
        stage, bo = _stage_double(close, b.i, neck, inv, direction, float(atr[-1]), tgt)
        if stage is None:
            return
        # skip completed moves that already tagged the target and reversed
        if bo is not None:
            # Only drop a pattern once the full measured move has been tagged
            # and price has given the breakout back. 95% was too tight (HAVELLS
            # W high 1221 vs target ~1270 was skipped).
            if direction == "long" and np.nanmax(high[bo:]) >= tgt and close[-1] < neck:
                return
            if direction == "short" and np.nanmin(low[bo:]) <= tgt and close[-1] > neck:
                return
        q = _quality_base(similar, height, width, stage)
        # prefer a higher second bottom (bullish) / lower second top (bearish)
        if kind == "W" and b.price >= a.price:
            q += 4
        if kind == "M" and b.price <= a.price:
            q += 4
        q = float(min(99.0, q))
        notes = (f"{'bottoms' if kind=='W' else 'tops'} {_r(a.price)} / {_r(b.price)} "
                 f"({similar*100:.1f}% apart); height {height*100:.1f}%")
        if bo is not None:
            notes += f"; breakout {_d(idx, bo)}"
        hits.append(Hit(
            symbol=symbol, pattern=pattern, direction=direction, stage=stage,
            neckline=neck, target=tgt, invalidation=inv, last_close=float(close[-1]),
            start=_d(idx, a.i), end=_d(idx, b.i), quality=q, notes=notes,
            breakout_date=_d(idx, bo) if bo is not None else None,
            points={"kind": kind, "a": (a.i, a.price), "b": (b.i, b.price),
                    "neck_i": neck_i, "neck": neck, "target": tgt, "inv": inv},
        ))

    for i in range(len(lows)):
        for j in range(i + 1, len(lows)):
            # skip if a lower swing low sits between them (not a clean W)
            mid_lows = [s for s in lows if lows[i].i < s.i < lows[j].i]
            if mid_lows and min(s.price for s in mid_lows) < min(lows[i].price, lows[j].price) * 0.985:
                continue
            consider(lows[i], lows[j], "W")
    for i in range(len(highs)):
        for j in range(i + 1, len(highs)):
            mid_highs = [s for s in highs if highs[i].i < s.i < highs[j].i]
            if mid_highs and max(s.price for s in mid_highs) > max(highs[i].price, highs[j].price) * 1.015:
                continue
            consider(highs[i], highs[j], "M")
    return _dedupe_same(hits)


def detect_hs(symbol: str, idx: pd.DatetimeIndex, high: np.ndarray,
              low: np.ndarray, close: np.ndarray, atr: np.ndarray,
              swings: list[Swing]) -> list[Hit]:
    hits: list[Hit] = []
    n = len(close)
    # Need 5 alternating swings: H L H L H  (bear) or L H L H L (bull)
    for s in range(len(swings) - 4):
        w = swings[s:s + 5]
        kinds = "".join(x.kind for x in w)
        if kinds not in ("HLHLH", "LHLHL"):
            continue
        width = w[4].i - w[0].i
        if width < HS_MIN_WIDTH or width > HS_MAX_WIDTH:
            continue
        if n - 1 - w[4].i > max(FORMING_MAX_AGE, RETEST_MAX_AGE + 15):
            continue
        if kinds == "HLHLH":
            ls, t1, head, t2, rs = w
            if not (head.price >= ls.price * (1 + HS_HEAD_MIN) and head.price >= rs.price * (1 + HS_HEAD_MIN)):
                continue
            similar = abs(ls.price - rs.price) / max(ls.price, rs.price)
            if similar > HS_SHOULDER:
                continue
            # neckline through the two troughs
            if t2.i == t1.i:
                continue
            slope = (t2.price - t1.price) / (t2.i - t1.i)
            mid_neck = 0.5 * (t1.price + t2.price)
            if mid_neck <= 0 or abs(t2.price - t1.price) / mid_neck > HS_NECK_MAX_SLOPE:
                continue
            neck_at = lambda i: t1.price + slope * (i - t1.i)  # noqa: E731
            neck_rs = neck_at(rs.i)
            neck_now = neck_at(n - 1)
            height = head.price - neck_at(head.i)
            if height <= 0 or height / head.price < 0.05:
                continue
            # right shoulder should form above the neckline
            if rs.price <= neck_rs:
                continue
            inv = max(rs.price, ls.price) + 0.15 * float(atr[rs.i])
            tgt = neck_rs - height
            direction, pattern = "short", "Head and shoulders"
            # breakout = close below neckline after RS
            after = np.arange(rs.i + 1, n)
            bo_hits = [int(i) for i in after if close[i] < neck_at(int(i))]
            failed = close[-1] > inv
        else:
            ls, p1, head, p2, rs = w  # inverse: lows at ls, head, rs
            if not (head.price <= ls.price * (1 - HS_HEAD_MIN) and head.price <= rs.price * (1 - HS_HEAD_MIN)):
                continue
            similar = abs(ls.price - rs.price) / max(ls.price, rs.price)
            if similar > HS_SHOULDER:
                continue
            if p2.i == p1.i:
                continue
            slope = (p2.price - p1.price) / (p2.i - p1.i)
            mid_neck = 0.5 * (p1.price + p2.price)
            if mid_neck <= 0 or abs(p2.price - p1.price) / mid_neck > HS_NECK_MAX_SLOPE:
                continue
            neck_at = lambda i: p1.price + slope * (i - p1.i)  # noqa: E731
            neck_rs = neck_at(rs.i)
            neck_now = neck_at(n - 1)
            height = neck_at(head.i) - head.price
            if height <= 0 or height / max(head.price, 1e-9) < 0.05:
                continue
            if rs.price >= neck_rs:
                continue
            inv = min(rs.price, ls.price) - 0.15 * float(atr[rs.i])
            tgt = neck_rs + height
            direction, pattern = "long", "Inverse head and shoulders"
            after = np.arange(rs.i + 1, n)
            bo_hits = [int(i) for i in after if close[i] > neck_at(int(i))]
            failed = close[-1] < inv
            t1, t2 = p1, p2  # for points

        # Invalidate if the right shoulder is later taken out.
        if direction == "short" and high[rs.i + 1:].size and float(high[rs.i + 1:].max()) > inv:
            continue
        if direction == "long" and low[rs.i + 1:].size and float(low[rs.i + 1:].min()) < inv:
            continue
        band = max(RETEST_PCT * abs(neck_now), float(atr[-1]))
        approach = max(0.08 * abs(neck_now), 2.0 * float(atr[-1]))
        if not bo_hits:
            if n - 1 - w[4].i > FORMING_MAX_AGE:
                continue
            if direction == "long" and not (inv < close[-1] <= neck_now):
                continue
            if direction == "short" and not (neck_now <= close[-1] < inv):
                continue
            if abs(close[-1] - neck_now) > approach:
                continue
            stage, bo = "forming", None
        else:
            bo = bo_hits[0]
            age = n - 1 - bo
            if direction == "short" and (close[-1] <= tgt or close[-1] > inv):
                continue
            if direction == "long" and (close[-1] >= tgt or close[-1] < inv):
                continue
            if direction == "short" and np.nanmin(low[bo:]) <= tgt and close[-1] > neck_at(n - 1):
                continue
            if direction == "long" and np.nanmax(high[bo:]) >= tgt and close[-1] < neck_at(n - 1):
                continue
            at_neck = abs(close[-1] - neck_now) <= band
            still_bo = (close[-1] < neck_now) if direction == "short" else (close[-1] > neck_now)
            if age <= RETEST_MAX_AGE and at_neck and age > BO_FRESH:
                stage = "retest"
            elif age <= 12 and still_bo:
                stage = "breakout"
            else:
                continue
        q = _quality_base(similar, height / mid_neck, width, stage, ideal_width=(20, 70))
        notes = (f"LS {_r(ls.price)}, head {_r(head.price)}, RS {_r(rs.price)} "
                 f"(shoulders {similar*100:.1f}% apart)")
        if bo is not None:
            notes += f"; breakout {_d(idx, bo)}"
        hits.append(Hit(
            symbol=symbol, pattern=pattern, direction=direction, stage=stage,
            neckline=neck_now, target=tgt, invalidation=inv, last_close=float(close[-1]),
            start=_d(idx, w[0].i), end=_d(idx, w[4].i), quality=q, notes=notes,
            breakout_date=_d(idx, bo) if bo is not None else None,
            points={"kind": "IHS" if direction == "long" else "HS",
                    "swings": [(x.i, x.price, x.kind) for x in w],
                    "neck": [neck_at(t1.i), neck_at(t2.i), neck_now],
                    "neck_i": [t1.i, t2.i, n - 1],
                    "target": tgt, "inv": inv},
        ))
    return _dedupe_same(hits)


def detect_flags(symbol: str, idx: pd.DatetimeIndex, high: np.ndarray,
                 low: np.ndarray, close: np.ndarray, open_: np.ndarray,
                 atr: np.ndarray) -> list[Hit]:
    hits: list[Hit] = []
    n = len(close)
    # Search poles that end in the last ~40 bars so the flag is current.
    for pole_len in range(POLE_MIN_BARS, POLE_MAX_BARS + 1):
        for end in range(max(pole_len, n - 45), n - FLAG_MIN_BARS):
            start = end - pole_len
            # bull pole: close-to-close or low-to-high
            up_move = high[end] - low[start]
            dn_move = high[start] - low[end]
            up_pct = up_move / low[start] if low[start] else 0
            dn_pct = dn_move / high[start] if high[start] else 0
            atr_e = float(atr[end]) if not math.isnan(atr[end]) else 0.0
            # directional purity: net close move at least 70% of the extreme move
            net = close[end] - close[start]
            bull = (up_pct >= POLE_MIN_PCT or up_move >= POLE_MIN_ATR * atr_e) and net > 0 and net >= 0.65 * up_move
            bear = (dn_pct >= POLE_MIN_PCT or dn_move >= POLE_MIN_ATR * atr_e) and net < 0 and (-net) >= 0.65 * dn_move
            if not bull and not bear:
                continue
            # flag window: from end+1 to now (or a sub-window)
            max_flag = min(FLAG_MAX_BARS, n - 1 - end)
            if max_flag < FLAG_MIN_BARS:
                continue
            flag_end = n - 1
            flag_len = flag_end - end
            if flag_len < FLAG_MIN_BARS:
                continue
            fh, fl = float(high[end + 1:flag_end + 1].max()), float(low[end + 1:flag_end + 1].min())
            if bull:
                pole_h = up_move
                retr = (high[end] - fl) / pole_h if pole_h else 1
                if not (FLAG_RETRACE[0] <= retr <= FLAG_RETRACE[1]):
                    continue
                # flag should not make a meaningful new high
                if fh > high[end] * 1.012:
                    continue
                # preferably flat-to-down flag (last close below/near pole high)
                neck = fh  # breakout level = flag high
                inv = fl - 0.1 * atr_e
                tgt = neck + pole_h
                direction, pattern = "long", "Bull flag"
                # skip if already lost the pole
                if close[-1] < close[start]:
                    continue
            else:
                pole_h = dn_move
                retr = (fh - low[end]) / pole_h if pole_h else 1
                if not (FLAG_RETRACE[0] <= retr <= FLAG_RETRACE[1]):
                    continue
                if fl < low[end] * 0.988:
                    continue
                neck = fl
                inv = fh + 0.1 * atr_e
                tgt = neck - pole_h
                direction, pattern = "short", "Bear flag"
                if close[-1] > close[start]:
                    continue
            stage, bo = _stage_double(close, end, neck, inv, direction, atr_e, tgt)
            if stage is None:
                continue
            if bo is not None:
                if direction == "long" and np.nanmax(high[bo:]) >= tgt and close[-1] < neck:
                    continue
                if direction == "short" and np.nanmin(low[bo:]) <= tgt and close[-1] > neck:
                    continue
            q = _quality_base(0.0, up_pct if bull else dn_pct, flag_len, stage,
                              ideal_width=(6, 15))
            # tighter flags + stronger poles score higher
            q = float(min(88.0, q + min(6.0, (up_pct if bull else dn_pct) / 0.15 * 3) - (6 if retr > 0.50 else 0)))
            notes = (f"pole {_r(low[start] if bull else high[start])} → "
                     f"{_r(high[end] if bull else low[end])} in {pole_len}d "
                     f"({(up_pct if bull else dn_pct)*100:.1f}%); "
                     f"flag retrace {retr*100:.0f}% over {flag_len}d")
            if bo is not None:
                notes += f"; breakout {_d(idx, bo)}"
            hits.append(Hit(
                symbol=symbol, pattern=pattern, direction=direction, stage=stage,
                neckline=neck, target=tgt, invalidation=inv, last_close=float(close[-1]),
                start=_d(idx, start), end=_d(idx, flag_end if stage == "forming" else (bo or flag_end)),
                quality=q, notes=notes,
                breakout_date=_d(idx, bo) if bo is not None else None,
                points={"kind": "FLAG", "dir": direction, "pole": (start, end),
                        "flag": (end + 1, flag_end), "neck": neck, "target": tgt, "inv": inv,
                        "box": (end + 1, flag_end, fh, fl)},
            ))
    return _dedupe_same(hits)


def detect_cup(symbol: str, idx: pd.DatetimeIndex, high: np.ndarray,
               low: np.ndarray, close: np.ndarray, atr: np.ndarray) -> list[Hit]:
    hits: list[Hit] = []
    n = len(close)
    # Right rim should be reasonably recent so the handle / breakout is live.
    min_right = max(CUP_MIN_WIDTH, n - 70)
    for right in range(min_right, n - HANDLE_BARS[0]):
        for width in range(CUP_MIN_WIDTH, CUP_MAX_WIDTH + 1):
            left = right - width
            if left < 0:
                break
            # rims = highest highs in 3-bar windows at each lip
            lwin = slice(max(0, left - 2), min(n, left + 3))
            rwin = slice(max(0, right - 2), min(n, right + 3))
            left_px = float(high[lwin].max())
            right_px = float(high[rwin].max())
            left_i = max(0, left - 2) + int(np.argmax(high[lwin]))
            right_i = max(0, right - 2) + int(np.argmax(high[rwin]))
            if right_i <= left_i:
                continue
            rim = max(left_px, right_px)
            if rim <= 0:
                continue
            if abs(left_px - right_px) / rim > CUP_RIM:
                continue
            pre = high[max(0, left_i - 15):left_i]
            if pre.size and float(pre.max()) > left_px * 1.06:
                continue  # left lip is mid-decline, not a real rim
            mid_slice = slice(left_i + 3, right_i - 2)
            if mid_slice.start >= mid_slice.stop:
                continue
            cup_low = float(low[mid_slice].min())
            cup_low_i = mid_slice.start + int(np.argmin(low[mid_slice]))
            depth = (rim - cup_low) / rim
            if not (CUP_DEPTH[0] <= depth <= CUP_DEPTH[1]):
                continue
            # rounded: low sits in the middle 60% of the cup span
            span = right_i - left_i
            rel = (cup_low_i - left_i) / span
            if not (0.20 <= rel <= 0.80):
                continue
            # some time spent near the lows (not a 1-bar V)
            near_low = np.sum(low[left_i:right_i + 1] <= cup_low + 0.30 * (rim - cup_low))
            if near_low < 5:
                continue
            # handle after the right rim
            h_from = right_i + 1
            if n - h_from < HANDLE_BARS[0]:
                continue
            h_to = min(n - 1, right_i + HANDLE_BARS[1])
            # handle may already have broken out — use bars until first close above rim, or h_to
            pre = close[h_from:h_to + 1]
            bo_rel = np.where(pre > rim)[0]
            h_end = h_from + int(bo_rel[0]) - 1 if len(bo_rel) and bo_rel[0] > 0 else (
                h_from - 1 if len(bo_rel) and bo_rel[0] == 0 else h_to
            )
            if h_end < h_from:
                # immediate breakout with no handle pullback
                continue
            h_len = h_end - h_from + 1
            if h_len < HANDLE_BARS[0]:
                continue
            h_low = float(low[h_from:h_end + 1].min())
            h_low_i = h_from + int(np.argmin(low[h_from:h_end + 1]))
            retr = (rim - h_low) / (rim - cup_low) if rim > cup_low else 1
            if not (HANDLE_RETRACE[0] <= retr <= HANDLE_RETRACE[1]):
                continue
            # handle stays in the upper half of the cup
            if h_low < cup_low + 0.45 * (rim - cup_low):
                continue
            inv = h_low - 0.15 * float(atr[h_low_i])
            tgt = rim + (rim - cup_low)
            direction, pattern = "long", "Cup and handle"
            stage, bo = _stage_double(close, h_end, rim, inv, direction, float(atr[-1]), tgt)
            if stage is None:
                continue
            if bo is not None and np.nanmax(high[bo:]) >= tgt and close[-1] < rim:
                continue
            similar = abs(left_px - right_px) / rim
            q = float(min(99.0, _quality_base(similar, depth, span, stage, ideal_width=(30, 80))))
            notes = (f"rims {_r(left_px)} / {_r(right_px)}; cup low {_r(cup_low)} "
                     f"({depth*100:.0f}% deep); handle retrace {retr*100:.0f}%")
            if bo is not None:
                notes += f"; breakout {_d(idx, bo)}"
            hits.append(Hit(
                symbol=symbol, pattern=pattern, direction=direction, stage=stage,
                neckline=rim, target=tgt, invalidation=inv, last_close=float(close[-1]),
                start=_d(idx, left_i), end=_d(idx, h_end), quality=q, notes=notes,
                breakout_date=_d(idx, bo) if bo is not None else None,
                points={"kind": "CUP", "left": (left_i, left_px), "right": (right_i, right_px),
                        "low": (cup_low_i, cup_low), "handle": (h_from, h_end, h_low),
                        "neck": rim, "target": tgt, "inv": inv},
            ))
    return _dedupe_same(hits)


def _dedupe_same(hits: list[Hit]) -> list[Hit]:
    """Keep the highest-quality hit per (pattern, stage cluster) with overlapping dates."""
    if not hits:
        return []
    hits = sorted(hits, key=lambda h: -h.quality)
    kept: list[Hit] = []
    for h in hits:
        overlap = False
        for k in kept:
            if k.pattern != h.pattern or k.direction != h.direction:
                continue
            # same structure if neckline and end dates are close
            if abs(k.neckline - h.neckline) / max(k.neckline, 1e-9) < 0.02 and k.end == h.end:
                overlap = True
                break
            if k.start == h.start and k.pattern == h.pattern:
                overlap = True
                break
        if not overlap:
            kept.append(h)
    # cap flags / cups per symbol (noisier)
    flags = [h for h in kept if "flag" in h.pattern.lower()]
    rest = [h for h in kept if "flag" not in h.pattern.lower()]
    if len(flags) > 1:
        flags = sorted(flags, key=lambda h: -h.quality)[:1]
    cups = [h for h in rest if "Cup" in h.pattern]
    rest = [h for h in rest if "Cup" not in h.pattern]
    if len(cups) > 1:
        cups = sorted(cups, key=lambda h: -h.quality)[:1]
    # one W and one M is fine; one H&S each way is fine
    return rest + flags + cups


def scan_symbol(symbol: str, df: pd.DataFrame, source: str) -> list[Hit]:
    if df is None or len(df) < 80:
        return []
    # last LOOKBACK + warmup bars
    df = df.iloc[-(LOOKBACK + WARMUP):].copy()
    high = df["high"].to_numpy(float)
    low = df["low"].to_numpy(float)
    close = df["close"].to_numpy(float)
    open_ = df["open"].to_numpy(float)
    atr = wilder_atr(high, low, close)
    swings = find_swings(high, low, atr)
    idx = df.index
    hits: list[Hit] = []
    hits += detect_double(symbol, idx, high, low, close, atr, swings)
    hits += detect_hs(symbol, idx, high, low, close, atr, swings)
    hits += detect_flags(symbol, idx, high, low, close, open_, atr)
    hits += detect_cup(symbol, idx, high, low, close, atr)
    for h in hits:
        h.data_source = source
    return hits


# ============================================================================
# CLI
# ============================================================================

STAGE_RANK = {"retest": 0, "breakout": 1, "forming": 2}


def scan_all(symbols: list[str], lots: dict, offline: bool, to_d: dt.date) -> tuple[list[Hit], dict, dict]:
    keys = smc_scan.load_instruments()
    up = smc_scan.UpstoxRO() if not offline else None
    if not offline:
        prefetch_yf_recent(symbols, to_d)
    hits: list[Hit] = []
    srcs: dict[str, str] = {}
    rejected: dict[str, str] = {}
    t0 = time.time()
    for n, s in enumerate(symbols, 1):
        try:
            df, src = get_daily(s, keys.get(s), up, to_d, offline)
        except Exception as e:
            rejected[s] = f"fetch {type(e).__name__}: {smc_scan.scrub(str(e))[:80]}"
            continue
        srcs[s] = src
        if df is None or len(df) < 80:
            rejected[s] = "insufficient daily bars"
            continue
        try:
            hs = scan_symbol(s, df, src)
            hits.extend(hs)
        except Exception as e:
            rejected[s] = f"scan {type(e).__name__}: {smc_scan.scrub(str(e))[:80]}"
        if n % 25 == 0:
            smc_scan.log(f"scanned {n}/{len(symbols)} ({time.time()-t0:.0f}s, {len(hits)} hits)")
    hits.sort(key=lambda h: (STAGE_RANK.get(h.stage, 9), -h.quality, h.symbol))
    hits = _select_hits(hits)
    meta = dict(
        sources={k: sum(1 for v in srcs.values() if v == k or v.startswith(k))
                 for k in ("upstox", "yfinance", "cache", "upstox+yf")},
        rejected_n=len(rejected),
    )
    return hits, srcs, {**meta, "rejected": rejected}


def _family(pattern: str) -> str:
    p = pattern.lower()
    if "flag" in p:
        return "flag"
    if "cup" in p:
        return "cup"
    if "head" in p:
        return "hs"
    if p.startswith("w") or p.startswith("m"):
        return "double"
    return p


def _select_hits(hits: list[Hit]) -> list[Hit]:
    """Keep high-quality, actionable hits; at most two families per symbol.

    Forming flags and shallow-approach flags are the noisiest family, so they
    only pass when price is already hugging the flag boundary.
    """
    kept: list[Hit] = []
    per: dict[str, list[Hit]] = {}
    for h in hits:
        if h.quality < 70:
            continue
        if h.direction == "long":
            risk = h.last_close - h.invalidation
            reward = h.target - h.last_close
        else:
            risk = h.invalidation - h.last_close
            reward = h.last_close - h.target
        if risk <= 0 or reward / risk < 0.8:
            continue
        neck_dist = abs(h.last_close - h.neckline) / max(abs(h.neckline), 1e-9)
        fam = _family(h.pattern)
        # Forming flags are too noisy for v1; only publish flag breakouts/retests.
        if fam == "flag" and h.stage == "forming":
            continue
        if fam == "cup" and h.stage == "forming" and (neck_dist > 0.03 or h.quality < 85):
            continue
        if h.stage == "forming" and fam in ("double", "hs") and (h.quality < 75 or neck_dist > 0.05):
            continue
        fams = {_family(x.pattern) for x in per.get(h.symbol, [])}
        if h.symbol in per and (fam in fams or len(per[h.symbol]) >= 2):
            continue
        per.setdefault(h.symbol, []).append(h)
        kept.append(h)
    kept.sort(key=lambda h: (STAGE_RANK.get(h.stage, 9), -h.quality, h.symbol))
    return kept


def _hit_dict(h: Hit) -> dict:
    row = h.row()
    points = {k: v for k, v in (h.points or {}).items() if k != "swings"}
    row["points"] = smc_scan.jsonable(points)
    return row


def build_payload(hits: list[Hit], asof: str, generated: str, universe: int,
                  runtime_s: float, extra_meta: dict, session_open: bool) -> dict:
    return dict(
        asof=asof,
        session_in_progress=session_open,
        generated=generated,
        universe=universe,
        n_hits=len(hits),
        runtime_s=runtime_s,
        stale_after_min=STALE_AFTER_MIN,
        filters=dict(
            lookback=LOOKBACK, similar_bottoms=DM_SIMILAR, min_width_wm=DM_MIN_WIDTH,
            cup_depth=list(CUP_DEPTH), pole_min_pct=POLE_MIN_PCT, retest_pct=RETEST_PCT,
            breakout_fresh_bars=BO_FRESH,
        ),
        hits=[_hit_dict(h) for h in hits],
        sources=extra_meta.get("sources"),
        rejected_n=extra_meta.get("rejected_n"),
        publish_note=PUBLISH_NOTE,
    )


def write_outputs(payload: dict, outdir: Path) -> tuple[Path, Path]:
    outdir.mkdir(parents=True, exist_ok=True)
    asof = payload["asof"]
    jp = outdir / f"patterns_{asof}.json"
    cp = outdir / f"patterns_{asof}.csv"
    text = json.dumps(smc_scan.jsonable(payload), indent=1)
    jp.write_text(text)
    cols = ["symbol", "pattern", "direction", "stage", "neckline", "target",
            "invalidation", "last_close", "rr", "start", "end", "quality",
            "breakout_date", "notes", "data_source"]
    with cp.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for h in payload["hits"]:
            w.writerow({k: "" if h.get(k) is None else h.get(k, "") for k in cols})
    (outdir / "latest.json").write_text(text)
    (outdir / "latest.csv").write_text(cp.read_text())
    return jp, cp


def run(symbols: str = "", offline: bool = False, asof: str = "",
        outdir: str | Path | None = None, write_files: bool = True) -> dict:
    """Scan and return the publishable payload. Does not print tokens."""
    smc_scan.configure_dirs(os.environ.get("SMC_DATA_DIR") or None)
    t0 = time.time()
    try:
        uni = smc_scan.load_universe()
    except SystemExit:
        uni = {}
    if symbols:
        # Lot size is not used by the detectors. A named list still scans if
        # the NSE lot-size file is unreachable.
        want = [s.strip().upper() for s in symbols.split(",") if s.strip()]
        uni = {s: uni.get(s) for s in want}
    elif not uni:
        raise SystemExit("No F&O lot-size list found")
    to_d = dt.date.fromisoformat(asof) if asof else _ist_now().date()
    names = list(uni.keys())
    smc_scan.log(f"universe {len(names)}  asof {to_d}  offline={offline}")
    hits, _srcs, meta = scan_all(names, uni, offline, to_d)
    session_open = (to_d >= _ist_now().date()) and not _session_complete()
    generated = smc_scan.now_ist().isoformat(timespec="seconds")
    payload = smc_scan.jsonable(build_payload(
        hits, to_d.isoformat(), generated, len(names),
        round(time.time() - t0, 1), meta, session_open,
    ))
    if write_files:
        dest = Path(outdir) if outdir else HERE / ".cache"
        jp, _cp = write_outputs(payload, dest)
        smc_scan.log(f"done in {time.time()-t0:.0f}s -> {jp} ({payload['n_hits']} hits)")
    return payload


def main() -> None:
    ap = argparse.ArgumentParser(description="Daily chart-pattern scanner (NSE F&O)")
    ap.add_argument("--symbols", default="", help="Comma-separated symbols (default: full F&O universe)")
    ap.add_argument("--offline", action="store_true", help="Reuse cached daily bars only")
    ap.add_argument("--asof", default="", help="YYYY-MM-DD upper date (default: today IST)")
    ap.add_argument("--outdir", default="", help="Where to write patterns JSON/CSV (default: scripts/patterns/.cache)")
    a = ap.parse_args()
    payload = run(symbols=a.symbols, offline=a.offline, asof=a.asof, outdir=a.outdir or None)
    summary = {
        "asof": payload["asof"],
        "session_in_progress": payload["session_in_progress"],
        "generated": payload["generated"],
        "universe": payload["universe"],
        "n_hits": payload["n_hits"],
        "runtime_s": payload["runtime_s"],
        "hits": [
            {k: h[k] for k in (
                "symbol", "pattern", "direction", "stage", "neckline", "target",
                "invalidation", "last_close", "rr", "quality", "breakout_date",
            )}
            for h in payload["hits"]
        ],
    }
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
