#!/usr/bin/env python3
"""Standalone NSE live-feed recorder for the order-block board test.

Read-only market data. Token is read from UPSTOX_ANALYTICS_TOKEN at runtime
and is never printed, logged, written or committed.

Usage:
  recorder.py prepare              # universe, ADR, prev OI, replay of last session
  recorder.py selftest             # auth, websocket, protobuf, ranking rehearsal
  recorder.py run --session YYYY-MM-DD [--start HH:MM] [--stop HH:MM]
  recorder.py status
"""
from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import random
import re
import signal
import ssl
import sys
import time
import traceback
import uuid
import datetime as dt
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse, urlunparse

import requests

ROOT = Path(os.environ.get("LIVEFEED_ROOT") or Path(__file__).resolve().parent)
PROTO_DIR = ROOT / "proto"
sys.path.insert(0, str(PROTO_DIR))
import MarketDataFeed_pb2 as pb  # noqa: E402

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
INSTR_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
LOTS_URL = "https://nsearchives.nseindia.com/content/fo/fo_mktlots.csv"
LOTS_FALLBACKS = [
    Path("/home/box/dalal-desk/smc/data/fo_mktlots.csv"),
    Path("/workspace/sat1128/lots.csv"),
    Path("/workspace/lots.csv"),
]
INDEX_SYMS = {"NIFTY", "BANKNIFTY", "FINNIFTY", "MIDCPNIFTY", "NIFTYNXT50", "NIFTYFPI", "SYMBOL"}
UA = "DalalDeskLivefeed/1.0"
AUTH_URL = "https://api.upstox.com/v3/feed/market-data-feed/authorize"
CANDLE_BASE = "https://api.upstox.com/v3/historical-candle"
CHOP_EFFICIENCY = 0.40
ADR_BARS = 50
MIN_ADR_BARS = 30
FULL_MODE_LIMIT = 2000
SUB_BATCH = 400
STATUS_EVERY_S = 60
BOARD_START = dt.time(9, 20)
MARKET_OPEN = dt.time(9, 15)
MARKET_CLOSE = dt.time(15, 30)
GAP_S = 15.0
DEFAULT_START = "09:00"
DEFAULT_STOP = "15:40"
BOARD_END = dt.time(15, 30)          # last minute board of the session
# Websocket keepalive. Upstox sends its own ping frames when idle and the
# websockets library answers them, so client pings are only a backstop.
PING_INTERVAL = 30
PING_TIMEOUT = 60
# During market hours, if nothing at all arrives for this long, force a reconnect.
STALE_RECONNECT_S = 45
# Reconnect backoff schedule (seconds); stays at the last value.
BACKOFF_SCHEDULE = [1, 2, 5, 10, 20, 30]
HEALTHY_CONNECTION_S = 60            # a connection that lived this long resets backoff
HOLIDAY_CHECK_AFTER = dt.time(9, 40)  # after this, "no live ticks" can mean a holiday
TICK_RETENTION_DAYS = 30
SESSIONS_DIRNAME = "sessions"
# Live Board API feed: compact latest state every few seconds + one line per minute.
LIVE_STATE_EVERY_S = 3
INDEX_KEYS = {"NSE_INDEX|Nifty 50": "NIFTY", "NSE_INDEX|Nifty Bank": "BANKNIFTY"}

_TOKEN_RE = re.compile(r"(?i)(bearer\s+)?[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,}")
_SECRET_QS_RE = re.compile(r"(?i)([?&](code|requestid|token|access_token|authorization)=)[^&]+")


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def iso(ts: dt.datetime | None = None) -> str:
    t = ts or now_ist()
    if t.tzinfo is None:
        t = t.replace(tzinfo=IST)
    return t.isoformat(timespec="seconds")


def token() -> str:
    tok = os.environ.get("UPSTOX_ANALYTICS_TOKEN") or ""
    if not tok.strip():
        raise SystemExit("UPSTOX_ANALYTICS_TOKEN is not set in the environment")
    return tok


def scrub(text: str) -> str:
    if not text:
        return text
    tok = os.environ.get("UPSTOX_ANALYTICS_TOKEN") or ""
    if tok:
        text = text.replace(tok, "[REDACTED]")
    text = _TOKEN_RE.sub("[REDACTED]", text)
    text = _SECRET_QS_RE.sub(r"\1[REDACTED]", text)
    return text


def safe_url(url: str) -> str:
    try:
        p = urlparse(url)
        return urlunparse((p.scheme, p.netloc, p.path, "", "", ""))
    except Exception:
        return "[unparseable-url]"


class Logger:
    def __init__(self, path: Path | None = None):
        self.path = path
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, *a: Any) -> None:
        line = f"{iso()} " + " ".join(str(x) for x in a)
        line = scrub(line)
        print(line, file=sys.stderr, flush=True)
        if not self.path:
            return
        # arm.sh already redirects stderr to this file; don't write twice
        try:
            if self.path.resolve() == Path("/proc/self/fd/2").resolve():
                return
        except Exception:
            pass
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


LOG = Logger()


def log(*a: Any) -> None:
    LOG.log(*a)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def atomic_json(path: Path, obj: Any) -> None:
    atomic_write(path, json.dumps(obj, indent=2, default=str) + "\n")


# ---------------------------------------------------------------------------
# Universe
# ---------------------------------------------------------------------------

def load_fo_symbols() -> dict[str, int | None]:
    txt = None
    try:
        r = requests.get(
            LOTS_URL,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.nseindia.com/"},
            timeout=20,
        )
        if r.status_code == 200 and "SYMBOL" in r.text[:800].upper():
            txt = r.text
            (ROOT / "fo_mktlots.csv").write_text(txt)
    except Exception as e:
        log("lots download failed:", scrub(str(e)))
    if txt is None:
        for p in [ROOT / "fo_mktlots.csv"] + LOTS_FALLBACKS:
            if p.exists():
                txt = p.read_text()
                log("lots from", p)
                break
    if txt is None:
        raise SystemExit("No F&O lot-size list found")
    rows = [[c.strip() for c in line.split(",")] for line in txt.splitlines() if line.strip()]
    out: dict[str, int | None] = {}
    for row in rows[1:]:
        if len(row) < 3:
            continue
        sym = row[1].upper()
        if not sym or sym in INDEX_SYMS:
            continue
        lot = None
        for v in row[2:]:
            if v.isdigit():
                lot = int(v)
                break
        out[sym] = lot
    return out


def load_or_refresh_instruments() -> list[dict]:
    cache = ROOT / "NSE_instruments.json.gz"
    fresh = cache.exists() and (time.time() - cache.stat().st_mtime) < 12 * 3600
    if not fresh:
        try:
            r = requests.get(INSTR_URL, timeout=60)
            r.raise_for_status()
            cache.write_bytes(r.content)
            log("refreshed instruments master", "bytes", len(r.content))
        except Exception as e:
            log("instruments download failed:", scrub(str(e)))
    if not cache.exists():
        fallback = Path("/home/box/dalal-desk/smc/data/NSE_instruments.json.gz")
        if fallback.exists():
            cache.write_bytes(fallback.read_bytes())
            log("instruments from smc cache")
    if not cache.exists():
        raise SystemExit("No instruments master available")
    return json.loads(gzip.decompress(cache.read_bytes()))


def expiry_ist(ms: int) -> dt.date:
    return dt.datetime.fromtimestamp(ms / 1000, tz=IST).date()


def build_universe(session_date: dt.date) -> dict:
    symbols = load_fo_symbols()
    instruments = load_or_refresh_instruments()
    eq: dict[str, dict] = {}
    futs: dict[str, list[dict]] = {}
    for i in instruments:
        if i.get("segment") == "NSE_EQ" and i.get("instrument_type") == "EQ":
            ts = (i.get("trading_symbol") or "").upper()
            if ts:
                eq[ts] = i
        if (
            i.get("segment") == "NSE_FO"
            and i.get("instrument_type") == "FUT"
            and i.get("asset_type") == "EQUITY"
            and not i.get("weekly")
        ):
            us = (i.get("underlying_symbol") or i.get("asset_symbol") or "").upper()
            if us:
                futs.setdefault(us, []).append(i)

    rows = []
    missing_eq = []
    missing_fut = []
    target_year, target_month = session_date.year, session_date.month
    for sym, lot in sorted(symbols.items()):
        e = eq.get(sym)
        if not e:
            missing_eq.append(sym)
            continue
        chosen = None
        cands = []
        for f in futs.get(sym, []):
            try:
                ed = expiry_ist(int(f["expiry"]))
            except Exception:
                continue
            if ed.year == target_year and ed.month == target_month and ed >= session_date:
                cands.append((ed, f))
        if cands:
            cands.sort(key=lambda x: x[0])
            chosen = cands[0]
        if not chosen:
            missing_fut.append(sym)
        rec = {
            "symbol": sym,
            "lot": lot,
            "cash_key": e["instrument_key"],
            "cash_name": e.get("name") or sym,
            "fut_key": chosen[1]["instrument_key"] if chosen else None,
            "fut_symbol": chosen[1].get("trading_symbol") if chosen else None,
            "fut_expiry": chosen[0].isoformat() if chosen else None,
            "fut_lot": chosen[1].get("lot_size") if chosen else None,
        }
        rows.append(rec)

    keys = []
    for r in rows:
        keys.append(r["cash_key"])
        if r["fut_key"]:
            keys.append(r["fut_key"])
    by_key = {}
    for r in rows:
        by_key[r["cash_key"]] = {"symbol": r["symbol"], "kind": "cash"}
        if r["fut_key"]:
            by_key[r["fut_key"]] = {"symbol": r["symbol"], "kind": "fut"}

    uni = {
        "generated": iso(),
        "session": session_date.isoformat(),
        "source": "fo_mktlots + Upstox NSE instruments master",
        "n_symbols": len(rows),
        "n_keys": len(keys),
        "missing_eq": missing_eq,
        "missing_fut": missing_fut,
        "instruments": rows,
        "by_key": by_key,
        "subscribe_keys": keys,
    }
    if len(keys) > FULL_MODE_LIMIT:
        raise SystemExit(f"subscribe set {len(keys)} exceeds full-mode cap {FULL_MODE_LIMIT}")
    atomic_json(ROOT / "universe.json", uni)
    log(
        "universe",
        len(rows),
        "symbols",
        len(keys),
        "keys",
        "missing_eq",
        len(missing_eq),
        "missing_fut",
        len(missing_fut),
    )
    return uni


def load_universe() -> dict:
    p = ROOT / "universe.json"
    if not p.exists():
        raise SystemExit("universe.json missing; run recorder.py prepare first")
    uni = json.loads(p.read_text())
    # Index chips for the Live Board (in memory only; universe.json is unchanged).
    for key, name in INDEX_KEYS.items():
        if key not in uni["by_key"]:
            uni["by_key"][key] = {"symbol": name, "kind": "index"}
            uni["subscribe_keys"].append(key)
    return uni


# ---------------------------------------------------------------------------
# Historical ADR / previous OI
# ---------------------------------------------------------------------------

class CandleClient:
    def __init__(self, min_interval: float = 0.22):
        self.s = requests.Session()
        self.s.headers.update({"Accept": "application/json", "User-Agent": UA})
        self.mi = min_interval
        self.last = 0.0

    def candles(self, key: str, to_d: str, from_d: str) -> list:
        path = f"{CANDLE_BASE}/{quote(key, safe='')}/days/1/{to_d}/{from_d}"
        last_err = None
        for attempt in range(4):
            w = self.mi - (time.time() - self.last)
            if w > 0:
                time.sleep(w)
            r = self.s.get(path, timeout=30, headers={"Authorization": "Bearer " + token()})
            self.last = time.time()
            if r.status_code == 200:
                return ((r.json().get("data") or {}).get("candles")) or []
            body = scrub(r.text[:200])
            last_err = f"HTTP {r.status_code}: {body}"
            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(1.5 * 2 ** attempt)
                continue
            raise RuntimeError(last_err)
        raise RuntimeError(f"retries exhausted: {last_err}")


def bars_to_rows(candles: list) -> list[dict]:
    rows = []
    for c in candles:
        ts = pd_ts(c[0])
        rows.append({
            "date": ts,
            "open": float(c[1]),
            "high": float(c[2]),
            "low": float(c[3]),
            "close": float(c[4]),
            "volume": float(c[5]) if len(c) > 5 and c[5] is not None else 0.0,
            "oi": float(c[6]) if len(c) > 6 and c[6] is not None else None,
        })
    rows.sort(key=lambda x: x["date"])
    # unique by date
    out = {}
    for r in rows:
        out[r["date"]] = r
    return [out[k] for k in sorted(out)]


def pd_ts(v) -> str:
    # Upstox ts is usually ISO; keep calendar date in IST
    t = dt.datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    return t.astimezone(IST).date().isoformat()


def prepare_adr(uni: dict, asof: dt.date, for_session: dt.date | None = None) -> dict:
    """Download daily candles through `asof` and rewrite adr.json.

    Cash history is stored at <root>/cache/daily/<SYM>_eq.json (created here;
    it is not in the git tree). The same in-memory bars are written straight
    to prev_ohlc.json for the board, so a missing cache directory cannot
    leave that file empty after a successful fetch.
    """
    from prev_ohlc import symbols_for_day, write_prev_ohlc
    cache_dir = ROOT / "cache" / "daily"
    cache_dir.mkdir(parents=True, exist_ok=True)
    client = CandleClient()
    from_d = (asof - dt.timedelta(days=120)).isoformat()
    to_d = asof.isoformat()
    adr_map = {}
    fetched: dict[str, list] = {}
    prev_oi = {}
    errors = []
    n = len(uni["instruments"])
    for i, rec in enumerate(uni["instruments"], 1):
        sym = rec["symbol"]
        try:
            cash_rows = client.candles(rec["cash_key"], to_d, from_d)
            cash = bars_to_rows(cash_rows)
            # persist compact under /opt/livefeed/cache/daily on the droplet
            atomic_json(cache_dir / f"{sym}_eq.json", cash)
            fetched[sym] = cash
            completed = [r for r in cash if r["date"] <= to_d]
            window = completed[-ADR_BARS:]
            if len(window) < MIN_ADR_BARS:
                raise RuntimeError(f"only {len(window)} daily bars")
            ranges = [r["high"] - r["low"] for r in window]
            adr = sum(ranges) / len(ranges)
            last = completed[-1]
            adr_map[sym] = {
                "adr": round(adr, 6),
                "n_bars": len(window),
                "from": window[0]["date"],
                "to": window[-1]["date"],
                "last_open": last["open"],
                "last_high": last["high"],
                "last_low": last["low"],
                "last_close": last["close"],
                "last_volume": last["volume"],
                "prev_close": completed[-2]["close"] if len(completed) > 1 else None,
            }
        except Exception as e:
            errors.append({"symbol": sym, "kind": "cash", "error": scrub(str(e))})
            log("ADR fail", sym, scrub(str(e)))
        if rec.get("fut_key"):
            try:
                fut_rows = bars_to_rows(client.candles(rec["fut_key"], to_d, from_d))
                atomic_json(cache_dir / f"{sym}_fut.json", fut_rows)
                completed = [r for r in fut_rows if r["date"] <= to_d]
                if completed:
                    last = completed[-1]
                    prev = completed[-2] if len(completed) > 1 else None
                    prev_oi[sym] = {
                        "oi": last["oi"],
                        "date": last["date"],
                        "close": last["close"],
                        "open": last["open"],
                        "high": last["high"],
                        "low": last["low"],
                        "prev_oi": prev["oi"] if prev else None,
                        "prev_close": prev["close"] if prev else None,
                        "prev_date": prev["date"] if prev else None,
                    }
            except Exception as e:
                errors.append({"symbol": sym, "kind": "fut", "error": scrub(str(e))})
                log("OI fail", sym, scrub(str(e)))
        if i % 25 == 0 or i == n:
            log(f"history {i}/{n}")

    payload = {
        "generated": iso(),
        "asof": asof.isoformat(),
        "adr_bars": ADR_BARS,
        "n": len(adr_map),
        "errors": errors,
        "adr": adr_map,
        "fut": prev_oi,
    }
    atomic_json(ROOT / "adr.json", payload)
    log("ADR ready", len(adr_map), "of", n, "errors", len(errors))
    ohlc = symbols_for_day(fetched, to_d)
    if ohlc:
        prev_payload = {
            "date": to_d,
            "for_session": for_session.isoformat() if for_session else None,
            "source": "upstox_daily",
            "symbols": ohlc,
        }
        write_prev_ohlc(ROOT / "prev_ohlc.json", prev_payload)
        log("prev_ohlc", to_d, "for", prev_payload["for_session"], "n", len(ohlc), "source", "upstox_daily")
    else:
        log("prev_ohlc not written; no daily bar dated", to_d, "errors", len(errors))
    return payload


def publish_prev_ohlc(session_day: dt.date) -> None:
    """Write prev_ohlc.json from cache/daily if that directory already exists.

    Does not call Upstox. An empty result does not replace a file that already
    has symbols. The morning fetch writes the file itself from the candles.
    """
    from prev_ohlc import build_payload, write_prev_ohlc
    extra = set()
    hol = ROOT / "holidays.json"
    if hol.exists():
        try:
            extra = set(json.loads(hol.read_text()).get("holidays") or [])
        except Exception:
            extra = set()
    payload = build_payload(ROOT, session_day, extra)
    if not payload.get("n"):
        log("prev_ohlc unchanged; no cached daily bar for", payload.get("date"), "(cache/daily is absent until a fetch)")
        return
    write_prev_ohlc(ROOT / "prev_ohlc.json", payload)
    log("prev_ohlc", payload.get("date"), "for", payload.get("for_session"), "n", payload.get("n"), "source", payload.get("source"))


def _saved_prev_ohlc() -> dict:
    path = ROOT / "prev_ohlc.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except Exception:
        return {}


def load_adr() -> dict:
    p = ROOT / "adr.json"
    if not p.exists():
        raise SystemExit("adr.json missing; run recorder.py prepare first")
    return json.loads(p.read_text())


# ---------------------------------------------------------------------------
# Ranking
# ---------------------------------------------------------------------------

def oi_tag(price_chg: float, oi_chg: float | None) -> str | None:
    if oi_chg is None:
        return None
    # ties on zero change are not tagged as buildup
    if price_chg > 0 and oi_chg > 0:
        return "long buildup"
    if price_chg < 0 and oi_chg > 0:
        return "short buildup"
    if price_chg > 0 and oi_chg < 0:
        return "short covering"
    if price_chg < 0 and oi_chg < 0:
        return "long unwinding"
    return "neutral"


def rank_board(
    snapshots: list[dict],
    asof: str,
    chop_eff: float = CHOP_EFFICIENCY,
) -> dict:
    ranked = []
    skipped = []
    chopped = []
    for s in snapshots:
        if s.get("ltp") is None or s.get("open") is None or not s.get("adr"):
            skipped.append({"symbol": s["symbol"], "reason": "missing ltp/open/adr"})
            continue
        if s["adr"] <= 0:
            skipped.append({"symbol": s["symbol"], "reason": "adr<=0"})
            continue
        move = s["ltp"] - s["open"]
        strength = move / s["adr"]
        hi = s.get("high") if s.get("high") is not None else max(s["ltp"], s["open"])
        lo = s.get("low") if s.get("low") is not None else min(s["ltp"], s["open"])
        rng = hi - lo
        eff = abs(move) / rng if rng > 0 else 1.0
        chg_pct = (move / s["open"] * 100.0) if s["open"] else None
        oi0 = s.get("prev_oi")
        oi1 = s.get("oi")
        oi_chg = (oi1 - oi0) if (oi0 is not None and oi1 is not None) else None
        oi_chg_pct = (oi_chg / oi0 * 100.0) if (oi_chg is not None and oi0) else None
        rec = {
            "symbol": s["symbol"],
            "ltp": round(s["ltp"], 4),
            "open": round(s["open"], 4),
            "high": round(hi, 4),
            "low": round(lo, 4),
            "move": round(move, 4),
            "change_pct": None if chg_pct is None else round(chg_pct, 3),
            "adr": round(s["adr"], 4),
            "strength": round(strength, 4),
            "efficiency": round(eff, 4),
            "choppy": bool(rng > 0 and eff < chop_eff),
            "oi": oi1,
            "prev_oi": oi0,
            "oi_chg": None if oi_chg is None else round(oi_chg, 2),
            "oi_chg_pct": None if oi_chg_pct is None else round(oi_chg_pct, 3),
            "oi_tag": oi_tag(move, oi_chg),
            "fut_ltp": s.get("fut_ltp"),
        }
        if rec["choppy"]:
            chopped.append(rec)
        else:
            ranked.append(rec)

    ranked.sort(key=lambda x: x["strength"], reverse=True)
    bullish = ranked[:20]
    bearish = list(reversed(ranked[-20:])) if ranked else []
    # if a name is both (tiny universe), that's fine
    board = {
        "asof": asof,
        "chop_efficiency_min": chop_eff,
        "n_input": len(snapshots),
        "n_ranked": len(ranked),
        "n_choppy": len(chopped),
        "n_skipped": len(skipped),
        "skipped": skipped,
        "bullish": bullish,
        "bearish": bearish,
        "picks_bull": bullish[:5],
        "picks_bear": bearish[:5],
        "choppy_sample": chopped[:15],
    }
    return board


def replay_last_session(uni: dict, adr: dict) -> dict:
    """Build a board from the last completed cash/fut daily bars.

    Strength uses last session's (close-open)/ADR, where ADR is the 50-day
    average range *before* that session, so the replay matches a live read.
    """
    asof = adr["asof"]
    snapshots = []
    for rec in uni["instruments"]:
        sym = rec["symbol"]
        cash_p = ROOT / "cache" / "daily" / f"{sym}_eq.json"
        fut_p = ROOT / "cache" / "daily" / f"{sym}_fut.json"
        if not cash_p.exists():
            continue
        cash = json.loads(cash_p.read_text())
        if len(cash) < MIN_ADR_BARS + 1:
            continue
        last = cash[-1]
        # ADR excluding the last bar
        window = cash[:-1][-ADR_BARS:]
        if len(window) < MIN_ADR_BARS:
            continue
        adr_v = sum(r["high"] - r["low"] for r in window) / len(window)
        snap = {
            "symbol": sym,
            "ltp": last["close"],
            "open": last["open"],
            "high": last["high"],
            "low": last["low"],
            "adr": adr_v,
            "oi": None,
            "prev_oi": None,
            "fut_ltp": None,
        }
        if fut_p.exists():
            fut = json.loads(fut_p.read_text())
            if fut and fut[-1]["date"] == last["date"]:
                snap["oi"] = fut[-1]["oi"]
                snap["fut_ltp"] = fut[-1]["close"]
                if len(fut) > 1:
                    snap["prev_oi"] = fut[-2]["oi"]
        snapshots.append(snap)
    board = rank_board(snapshots, asof=asof + " 15:30 replay")
    atomic_json(ROOT / "replay_board.json", board)
    log(
        "replay board",
        asof,
        "ranked",
        board["n_ranked"],
        "choppy",
        board["n_choppy"],
        "bull",
        ",".join(x["symbol"] for x in board["picks_bull"]),
        "bear",
        ",".join(x["symbol"] for x in board["picks_bear"]),
    )
    return board


# ---------------------------------------------------------------------------
# Feed decode / record / rank live
# ---------------------------------------------------------------------------

def day_ohlc_from_feed(market_ff) -> tuple:
    open_ = high = low = close = vol = None
    for ohlc in market_ff.marketOHLC.ohlc:
        interval = (ohlc.interval or "").lower()
        if interval in ("1d", "d", "day", "1day", "daily"):
            return ohlc.open, ohlc.high, ohlc.low, ohlc.close, ohlc.vol
        # keep last seen as fallback
        open_, high, low, close, vol = ohlc.open, ohlc.high, ohlc.low, ohlc.close, ohlc.vol
    return open_, high, low, close, vol


def extract_tick(feed) -> dict:
    out = {}
    if feed.HasField("fullFeed"):
        ff = feed.fullFeed
        if ff.HasField("marketFF"):
            m = ff.marketFF
            if m.HasField("ltpc"):
                out["ltp"] = m.ltpc.ltp
                out["ltt"] = m.ltpc.ltt
                out["ltq"] = m.ltpc.ltq
                out["cp"] = m.ltpc.cp
            # proto3 scalars default to 0; still record them (volume/OI can be 0 at the open)
            out["vtt"] = m.vtt
            out["oi"] = m.oi
            out["atp"] = m.atp
            o, h, l, c, vol = day_ohlc_from_feed(m)
            if o is not None:
                out["open"], out["high"], out["low"], out["close"], out["vol"] = o, h, l, c, vol
            if m.marketLevel.bidAskQuote:
                q = m.marketLevel.bidAskQuote[0]
                out["bid"], out["ask"] = q.bidP, q.askP
        elif ff.HasField("indexFF"):
            m = ff.indexFF
            if m.HasField("ltpc"):
                out["ltp"] = m.ltpc.ltp
                out["ltt"] = m.ltpc.ltt
                out["cp"] = m.ltpc.cp
    elif feed.HasField("ltpc"):
        out["ltp"] = feed.ltpc.ltp
        out["ltt"] = feed.ltpc.ltt
        out["ltq"] = feed.ltpc.ltq
        out["cp"] = feed.ltpc.cp
    elif feed.HasField("firstLevelWithGreeks"):
        m = feed.firstLevelWithGreeks
        if m.HasField("ltpc"):
            out["ltp"] = m.ltpc.ltp
            out["ltt"] = m.ltpc.ltt
            out["cp"] = m.ltpc.cp
        if m.oi:
            out["oi"] = m.oi
        if m.vtt:
            out["vtt"] = m.vtt
    return out


class TickWriter:
    def __init__(self, session_dir: Path, session: str):
        self.dir = session_dir / "ticks"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.session = session
        self.fh = None
        self.hour = None
        self.path = None
        self.lines = 0

    def _open(self, hour: str) -> None:
        self.close()
        self.path = self.dir / f"ticks_{self.session}_{hour}.jsonl.gz"
        self.fh = gzip.open(self.path, "at", encoding="utf-8")
        self.hour = hour

    def write_many(self, recs: list[dict], when: dt.datetime) -> None:
        hour = when.strftime("%H")
        if hour != self.hour or self.fh is None:
            self._open(hour)
        assert self.fh is not None
        for r in recs:
            self.fh.write(json.dumps(r, separators=(",", ":")) + "\n")
            self.lines += 1

    def flush(self) -> None:
        if self.fh:
            self.fh.flush()

    def close(self) -> None:
        if self.fh:
            try:
                self.fh.close()
            except Exception:
                pass
        self.fh = None
        self.hour = None


class SessionState:
    def __init__(self, uni: dict, adr: dict, session_dir: Path, session: str, start: dt.datetime, stop: dt.datetime):
        self.uni = uni
        self.adr = adr
        self.session_dir = session_dir
        self.session = session
        self.start = start
        self.stop = stop
        self.writer = TickWriter(session_dir, session)
        self.by_key = uni["by_key"]
        self.cash_key = {r["symbol"]: r["cash_key"] for r in uni["instruments"]}
        self.fut_key = {r["symbol"]: r["fut_key"] for r in uni["instruments"]}
        self.sym_adr = {s: v["adr"] for s, v in (adr.get("adr") or {}).items()}
        # For a live session, previous OI is the last completed daily OI (asof).
        self.prev_oi = {s: v.get("oi") for s, v in (adr.get("fut") or {}).items()}
        self.cash: dict[str, dict] = {}
        self.fut: dict[str, dict] = {}
        self.index: dict[str, dict] = {}
        self.minute_bars: dict[str, dict[str, list]] = {}   # sym -> {"HH:MM": [o,h,l,c,vol,fut_c,oi]}
        self.cur_minute: str | None = None
        self.last_live_write = 0.0
        self.tick_count = 0
        self.msgs = 0
        self.decode_errors = 0
        self.connects = 0
        self.disconnects = 0
        self.reconnects = 0
        self.gaps = []
        self.last_msg_mono = None
        self.last_msg_ts = None
        self.last_feed_ts = None
        self.latencies_ms: list[float] = []
        self.max_latencies = 5000
        self.connected = False
        self.state = "starting"
        self.started_at = now_ist()
        self.last_board_min = None
        self.last_status = None
        self.errors: list[str] = []
        self.market_status = {}
        self.pid = os.getpid()
        self.live_msgs = 0          # messages of type live_feed (not the initial snapshot)
        self.initial_msgs = 0
        self.stale_reconnects = 0
        self.holiday = None
        self.first_snapshot_mono = None
        self.prior_live_msgs = 0
        try:
            prev = json.loads((session_dir / "status.json").read_text())
            self.prior_live_msgs = int(prev.get("live_messages") or 0)
        except Exception:
            pass
        self.conn_opened_mono = None
        bdir = session_dir / "board"
        self.board_minutes_written: set[str] = {
            f.stem.replace("board_", "") for f in bdir.glob("board_[0-9][0-9][0-9][0-9].json")
        } if bdir.exists() else set()

    def note_error(self, msg: str) -> None:
        msg = scrub(msg)
        log("error", msg)
        self.errors.append(f"{iso()} {msg}")
        self.errors = self.errors[-30:]

    def update_from_message(self, raw: bytes, recv_at: dt.datetime) -> None:
        try:
            fr = pb.FeedResponse()
            fr.ParseFromString(raw)
        except Exception as e:
            self.decode_errors += 1
            self.note_error(f"protobuf decode: {e}")
            return
        self.msgs += 1
        self.last_msg_mono = time.monotonic()
        self.last_msg_ts = recv_at
        try:
            ftype = int(fr.type)
        except Exception:
            ftype = -1
        if ftype == 1:
            self.live_msgs += 1
        elif ftype == 0:
            self.initial_msgs += 1
        if fr.currentTs:
            self.last_feed_ts = fr.currentTs
            try:
                # currentTs is epoch ms
                lat = recv_at.timestamp() * 1000 - fr.currentTs
                self.latencies_ms.append(lat)
                if len(self.latencies_ms) > self.max_latencies:
                    self.latencies_ms = self.latencies_ms[-self.max_latencies:]
            except Exception:
                pass
        if fr.HasField("marketInfo") and fr.marketInfo.segmentStatus:
            self.market_status = {k: int(v) for k, v in fr.marketInfo.segmentStatus.items()}
        recs = []
        for key, feed in fr.feeds.items():
            info = self.by_key.get(key)
            if not info:
                continue
            tick = extract_tick(feed)
            if not tick:
                continue
            sym, kind = info["symbol"], info["kind"]
            if kind == "index":
                store = self.index
            else:
                store = self.cash if kind == "cash" else self.fut
            st = store.get(sym) or {}
            st.update({k: v for k, v in tick.items() if v is not None})
            st["last_ts"] = iso(recv_at)
            st["ticks"] = st.get("ticks", 0) + 1
            store[sym] = st
            self.tick_count += 1
            rec = {"t": int(recv_at.timestamp() * 1000), "s": sym, "k": kind}
            for fld in ("ltp", "ltt", "ltq", "cp", "vtt", "oi", "atp", "open", "high", "low", "close", "vol", "bid", "ask"):
                if fld in tick and tick[fld] is not None:
                    rec[fld] = tick[fld]
            recs.append(rec)
        if recs:
            self.writer.write_many(recs, recv_at)
            try:
                self.update_minute_bars(recs, recv_at)
            except Exception as e:
                self.note_error(f"minute bars: {type(e).__name__}: {scrub(str(e))}")

    def update_minute_bars(self, recs: list[dict], recv_at: dt.datetime) -> None:
        """Maintain today's 1-minute bars (cash OHLC + volume, futures close + OI)."""
        for r in recs:
            kind = r.get("k")
            if kind not in ("cash", "fut"):
                continue
            ltp = r.get("ltp")
            if ltp is None:
                continue
            # Bucket by receive time so bars line up with the wall-clock minute roll.
            t = recv_at
            if not (dt.time(9, 15) <= t.time() < dt.time(15, 31)):
                continue
            minute = t.strftime("%H:%M")
            bars = self.minute_bars.setdefault(r["s"], {})
            b = bars.get(minute)
            if kind == "cash":
                if b is None:
                    bars[minute] = [ltp, ltp, ltp, ltp, r.get("vtt"), None, None]
                elif b[0] is None:
                    # futures tick created this minute first; start the cash bar now
                    b[0] = b[1] = b[2] = b[3] = ltp
                    if r.get("vtt") is not None:
                        b[4] = r.get("vtt")
                else:
                    b[1] = max(b[1], ltp)
                    b[2] = min(b[2], ltp)
                    b[3] = ltp
                    if r.get("vtt") is not None:
                        b[4] = r.get("vtt")
            else:
                if b is None:
                    bars[minute] = [None, None, None, None, None, ltp, r.get("oi")]
                else:
                    b[5] = ltp
                    if r.get("oi") is not None:
                        b[6] = r.get("oi")

    def live_dir(self) -> Path:
        d = ROOT / "live"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def publish_live_state(self, now: dt.datetime) -> None:
        syms = {}
        for rec in self.uni["instruments"]:
            sym = rec["symbol"]
            c = self.cash.get(sym) or {}
            f = self.fut.get(sym) or {}
            if not c and not f:
                continue
            syms[sym] = {
                "ltp": c.get("ltp"), "open": c.get("open"), "high": c.get("high"), "low": c.get("low"),
                "cp": c.get("cp"), "atp": c.get("atp"), "vtt": c.get("vtt"),
                "fut_ltp": f.get("ltp"), "oi": f.get("oi"), "prev_oi": self.prev_oi.get(sym),
            }
        idx = {}
        for name, v in self.index.items():
            ltp, cp = v.get("ltp"), v.get("cp")
            idx[name] = {
                "ltp": ltp, "prev_close": cp,
                "change": round(ltp - cp, 2) if (ltp is not None and cp) else None,
                "change_pct": round((ltp - cp) / cp * 100, 3) if (ltp is not None and cp) else None,
            }
        obj = {
            "asof": iso(now),
            "session": self.session,
            "recorder_state": self.state,
            "connected": self.connected,
            "market_status": self.market_status,
            "indices": idx,
            "symbols": syms,
        }
        atomic_json(self.live_dir() / "state.json", obj)
        self.last_live_write = time.monotonic()

    def roll_minute_bars(self, now: dt.datetime) -> None:
        """When the wall-clock minute changes, append the completed minute for every symbol."""
        minute = now.strftime("%H:%M")
        if self.cur_minute is None:
            self.cur_minute = minute
            return
        if minute == self.cur_minute:
            return
        done = self.cur_minute
        self.cur_minute = minute
        if not (dt.time(9, 15) <= dt.time.fromisoformat(done) <= dt.time(15, 30)):
            return
        rows = {}
        for sym, bars in self.minute_bars.items():
            b = bars.get(done)
            if b is not None:
                rows[sym] = b
        if not rows:
            return
        path = self.live_dir() / f"bars_1m_{self.session}.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"m": done, "s": rows}, separators=(",", ":")) + "\n")

    def maybe_gap(self, now: dt.datetime) -> None:
        if not self.connected or self.last_msg_mono is None:
            return
        t = now.timetz() if False else now.time()
        if not (MARKET_OPEN <= t <= MARKET_CLOSE):
            return
        silent = time.monotonic() - self.last_msg_mono
        if silent >= GAP_S:
            # record at most once per stretch until a message arrives
            if self.gaps and self.gaps[-1].get("open"):
                return
            self.gaps.append({"start": iso(now), "silent_s": round(silent, 1), "open": True})
            log("gap start, silent", round(silent, 1), "s")

    def close_gap(self) -> None:
        if self.gaps and self.gaps[-1].get("open"):
            self.gaps[-1]["open"] = False
            self.gaps[-1]["end"] = iso()
            log("gap end")

    def snapshots(self) -> list[dict]:
        out = []
        for rec in self.uni["instruments"]:
            sym = rec["symbol"]
            c = self.cash.get(sym) or {}
            f = self.fut.get(sym) or {}
            out.append({
                "symbol": sym,
                "ltp": c.get("ltp"),
                "open": c.get("open"),
                "high": c.get("high"),
                "low": c.get("low"),
                "adr": self.sym_adr.get(sym),
                "oi": f.get("oi"),
                "prev_oi": self.prev_oi.get(sym),
                "fut_ltp": f.get("ltp"),
            })
        return out

    def latency_stats(self) -> dict:
        xs = self.latencies_ms
        if not xs:
            return {"n": 0}
        srt = sorted(xs)
        def pct(p):
            return round(srt[min(len(srt) - 1, int(p / 100 * (len(srt) - 1)))], 1)
        return {
            "n": len(xs),
            "p50_ms": pct(50),
            "p95_ms": pct(95),
            "min_ms": round(srt[0], 1),
            "max_ms": round(srt[-1], 1),
        }

    def no_data(self) -> dict:
        missing_cash, missing_fut = [], []
        for rec in self.uni["instruments"]:
            sym = rec["symbol"]
            if sym not in self.cash or self.cash[sym].get("ltp") is None:
                missing_cash.append(sym)
            if rec.get("fut_key") and (sym not in self.fut or self.fut[sym].get("ltp") is None):
                missing_fut.append(sym)
        return {"cash": missing_cash, "fut": missing_fut}

    def status_obj(self) -> dict:
        nd = self.no_data()
        silent = None
        if self.last_msg_mono is not None:
            silent = round(time.monotonic() - self.last_msg_mono, 1)
        return {
            "asof": iso(),
            "session": self.session,
            "state": self.state,
            "pid": self.pid,
            "started_at": iso(self.started_at),
            "start": iso(self.start),
            "stop": iso(self.stop),
            "uptime_s": int((now_ist() - self.started_at).total_seconds()),
            "connected": self.connected,
            "connects": self.connects,
            "disconnects": self.disconnects,
            "reconnects": self.reconnects,
            "messages": self.msgs,
            "ticks": self.tick_count,
            "decode_errors": self.decode_errors,
            "cash_with_ltp": sum(1 for v in self.cash.values() if v.get("ltp") is not None),
            "fut_with_ltp": sum(1 for v in self.fut.values() if v.get("ltp") is not None),
            "universe": self.uni["n_symbols"],
            "keys": self.uni["n_keys"],
            "no_data_cash": nd["cash"],
            "no_data_fut": nd["fut"],
            "n_no_data_cash": len(nd["cash"]),
            "n_no_data_fut": len(nd["fut"]),
            "last_message": iso(self.last_msg_ts) if self.last_msg_ts else None,
            "silent_s": silent,
            "gaps": self.gaps,
            "n_gaps": len(self.gaps),
            "latency": self.latency_stats(),
            "market_status": self.market_status,
            "live_messages": self.live_msgs + self.prior_live_msgs,
            "initial_snapshot_messages": self.initial_msgs,
            "stale_reconnects": self.stale_reconnects,
            "holiday": self.holiday,
            "board_snapshots": len(self.board_minutes_written),
            "errors": self.errors,
        }

    def write_status(self) -> None:
        obj = self.status_obj()
        atomic_json(self.session_dir / "status.json", obj)
        atomic_json(ROOT / "status.json", obj)
        self.last_status = now_ist()
        self.writer.flush()

    def write_board_if_due(self, now: dt.datetime, force: bool = False) -> Path | None:
        if now.time() < BOARD_START and not force:
            return None
        if now.time() > dt.time(BOARD_END.hour, BOARD_END.minute, 59):
            # after 15:30 only a forced final board is allowed, labelled 1530
            if not force:
                return None
            now = now.replace(hour=BOARD_END.hour, minute=BOARD_END.minute, second=0, microsecond=0)
        minute = now.strftime("%H%M")
        if not force and minute == self.last_board_min:
            return None
        if force and minute == "1530" and (self.session_dir / "board" / "board_1530.json").exists():
            return None
        board = rank_board(self.snapshots(), asof=iso(now))
        path = self.session_dir / "board" / f"board_{minute}.json"
        atomic_json(path, board)
        atomic_json(self.session_dir / "board_latest.json", board)
        self.last_board_min = minute
        self.board_minutes_written.add(minute)
        log(
            "board",
            minute,
            "ranked",
            board["n_ranked"],
            "choppy",
            board["n_choppy"],
            "bull",
            ",".join(x["symbol"] for x in board["picks_bull"]) or "-",
            "bear",
            ",".join(x["symbol"] for x in board["picks_bear"]) or "-",
        )
        return path


# ---------------------------------------------------------------------------
# Websocket
# ---------------------------------------------------------------------------

def authorize_feed() -> str:
    r = requests.get(
        AUTH_URL,
        headers={"Authorization": "Bearer " + token(), "Accept": "application/json"},
        timeout=30,
    )
    if r.status_code != 200:
        raise RuntimeError(f"authorize HTTP {r.status_code}: {scrub(r.text[:200])}")
    data = r.json()
    uri = ((data.get("data") or {}).get("authorized_redirect_uri")) or ""
    if not uri.startswith("wss://"):
        raise RuntimeError("authorize did not return a wss URL")
    return uri


async def subscribe(ws, keys: list[str]) -> None:
    for i in range(0, len(keys), SUB_BATCH):
        batch = keys[i : i + SUB_BATCH]
        payload = {
            "guid": uuid.uuid4().hex[:20],
            "method": "sub",
            "data": {"mode": "full", "instrumentKeys": batch},
        }
        await ws.send(json.dumps(payload).encode("utf-8"))
        log("subscribed", len(batch), "keys", f"(batch {i // SUB_BATCH + 1})")
        await asyncio.sleep(0.15)


class StaleFeed(Exception):
    """No data arrived for too long during market hours; reconnect."""


def sd_notify(msg: str) -> None:
    """Minimal sd_notify (READY=1 / WATCHDOG=1). No-op outside systemd."""
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return
    try:
        import socket
        if addr.startswith("@"):
            addr = "\0" + addr[1:]
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            s.connect(addr)
            s.sendall(msg.encode())
        finally:
            s.close()
    except Exception:
        pass


def start_hard_stop_thread(state: "SessionState", grace_s: float = 45.0) -> None:
    """Last-resort exit if the asyncio loop or a close handshake hangs past stop."""
    import threading

    def _watch():
        deadline = state.stop + dt.timedelta(seconds=grace_s)
        while True:
            if now_ist() >= deadline:
                try:
                    state.writer.flush()
                    state.writer.close()
                except Exception:
                    pass
                log("hard-stop watchdog: still alive", int(grace_s), "s after", iso(state.stop), "- exiting")
                os._exit(0)
            time.sleep(5)

    threading.Thread(target=_watch, name="hard-stop", daemon=True).start()


# NSE trading holidays (weekday closures), from NSE circular NSE/CMTR/71775 and
# addendum NSE/CMTR/72260. 2027 is not published yet; unknown years rely on the
# runtime "no live ticks" check below.
HOLIDAY_CHECK_UNTIL = dt.time(15, 0)  # runtime holiday check only in the morning window


NSE_HOLIDAYS_2026 = {
    "2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03",
    "2026-04-14", "2026-05-01", "2026-05-28", "2026-06-26", "2026-09-14",
    "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24", "2026-12-25",
}


def known_holiday(day: dt.date) -> str | None:
    if day.weekday() >= 5:
        return "weekend"
    extra = ROOT / "holidays.json"
    hols = set(NSE_HOLIDAYS_2026)
    if extra.exists():
        try:
            hols |= set(json.loads(extra.read_text()).get("holidays") or [])
        except Exception:
            pass
    if day.isoformat() in hols:
        return "NSE holiday"
    return None


def cleanup_old_sessions(days: int = TICK_RETENTION_DAYS) -> None:
    import shutil
    cutoff = now_ist().date() - dt.timedelta(days=days)
    base = sessions_root()
    for d in base.iterdir():
        if not d.is_dir():
            continue
        try:
            day = dt.date.fromisoformat(d.name)
        except ValueError:
            continue
        if day < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            log("removed session older than", days, "days:", d.name)


def backoff_for(attempt: int) -> float:
    idx = min(attempt, len(BACKOFF_SCHEDULE) - 1)
    return float(BACKOFF_SCHEDULE[idx])


def in_market_hours(now: dt.datetime) -> bool:
    return MARKET_OPEN <= now.time() <= MARKET_CLOSE


async def stream_once(state: SessionState, stop_event: asyncio.Event) -> None:
    # authorize is a blocking HTTP call; keep it off the event loop so the
    # wall-clock board timer keeps ticking.
    uri = await asyncio.to_thread(authorize_feed)
    log("authorized, connecting to", safe_url(uri))
    ssl_ctx = ssl.create_default_context()
    async with websockets_connect(uri, ssl_ctx) as ws:
        state.connected = True
        state.connects += 1
        state.conn_opened_mono = time.monotonic()
        state.state = "connected"
        state.write_status()
        log("websocket open")
        await subscribe(ws, state.uni["subscribe_keys"])
        recv_task: asyncio.Task | None = None
        stop_task = asyncio.create_task(stop_event.wait())
        try:
            while not stop_event.is_set() and now_ist() < state.stop:
                if recv_task is None:
                    recv_task = asyncio.create_task(ws.recv())
                # shield: a wait() timeout must never cancel the pending recv()
                shielded = asyncio.shield(recv_task)
                done, _ = await asyncio.wait(
                    {shielded, stop_task}, timeout=2.0,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                now = now_ist()
                if stop_task in done or now >= state.stop:
                    break
                if not recv_task.done():
                    state.maybe_gap(now)
                    if (
                        in_market_hours(now)
                        and state.last_msg_mono is not None
                        and time.monotonic() - state.last_msg_mono >= STALE_RECONNECT_S
                    ):
                        state.stale_reconnects += 1
                        raise StaleFeed(
                            f"no data for {round(time.monotonic() - state.last_msg_mono)} s during market hours"
                        )
                    continue
                raw = recv_task.result()
                recv_task = None
                if isinstance(raw, str):
                    raw = raw.encode("utf-8")
                recv_at = now_ist()
                state.close_gap()
                state.update_from_message(raw, recv_at)
        finally:
            for task in (recv_task, stop_task):
                if task is not None and not task.done():
                    task.cancel()
        log("stream loop ending, stop or session close")


def websockets_connect(uri: str, ssl_ctx):
    import websockets
    return websockets.connect(
        uri,
        ssl=ssl_ctx,
        ping_interval=PING_INTERVAL,
        ping_timeout=PING_TIMEOUT,
        close_timeout=3,
        max_size=8 * 1024 * 1024,
        open_timeout=20,
    )


async def clock_loop(state: SessionState, stop_event: asyncio.Event) -> None:
    """Wall-clock timer: minute boards, status, stop time, holiday check, systemd watchdog.

    Runs independently of websocket message flow, so boards are written every
    minute even while the feed is disconnected or reconnecting.
    """
    session_day = dt.date.fromisoformat(state.session)
    while not stop_event.is_set():
        now = now_ist()
        sd_notify("WATCHDOG=1")
        if now >= state.start:
            try:
                state.roll_minute_bars(now)
                if time.monotonic() - state.last_live_write >= LIVE_STATE_EVERY_S:
                    state.publish_live_state(now)
            except Exception as e:
                state.note_error(f"live publish: {type(e).__name__}: {scrub(str(e))}")
        if now >= state.stop:
            log("stop time reached", iso(state.stop))
            try:
                # Advance two minutes so the last in-progress minute is flushed too.
                state.roll_minute_bars(state.stop + dt.timedelta(minutes=2))
                state.cur_minute = None
                state.publish_live_state(now)
            except Exception as e:
                state.note_error(f"final live publish: {type(e).__name__}: {scrub(str(e))}")
            stop_event.set()
            return
        if now >= state.start:
            try:
                if BOARD_START <= now.time() <= dt.time(BOARD_END.hour, BOARD_END.minute, 59):
                    # write the board for this minute shortly after the minute starts
                    minute = now.strftime("%H%M")
                    if minute != state.last_board_min and now.second >= 1:
                        state.write_board_if_due(now)
                if (state.last_status is None) or (now - state.last_status).total_seconds() >= STATUS_EVERY_S:
                    state.write_status()
            except Exception as e:
                state.note_error(f"clock loop: {type(e).__name__}: {scrub(str(e))}")
            # Runtime holiday check: on a trading weekday, if by 09:40 the socket
            # has delivered only the initial snapshot and no live updates, the
            # exchange is closed. Exit quietly (code 0) so systemd does not restart.
            if state.first_snapshot_mono is None and state.initial_msgs > 0:
                state.first_snapshot_mono = time.monotonic()
            snapshot_age = (
                time.monotonic() - state.first_snapshot_mono if state.first_snapshot_mono else 0
            )
            if (
                now.date() == session_day
                and HOLIDAY_CHECK_AFTER <= now.time() <= HOLIDAY_CHECK_UNTIL
                and state.holiday is None
                and state.connects > 0
                and state.live_msgs == 0
                and state.prior_live_msgs == 0
                and state.initial_msgs > 0
                and snapshot_age >= 120
            ):
                state.holiday = "no live ticks by 09:40 (exchange closed?)"
                log("holiday check:", state.holiday, "- exiting quietly")
                state.state = "holiday"
                stop_event.set()
                return
        # wake just after each second; cheap
        await asyncio.sleep(1.0)


async def run_session(state: SessionState) -> None:
    stop_event = asyncio.Event()

    def _stop(*_):
        log("signal received, stopping")
        state.state = "stopping"
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _stop)
        except NotImplementedError:
            signal.signal(sig, lambda *_: _stop())

    start_hard_stop_thread(state)
    clock_task = asyncio.create_task(clock_loop(state, stop_event))
    sd_notify("READY=1")

    if now_ist() >= state.stop:
        log("session stop time already passed; nothing to do")
        stop_event.set()

    # Wait until start time without holding a websocket
    if not stop_event.is_set() and now_ist() < state.start:
        state.state = "waiting"
        state.write_status()
        log("armed, waiting until", iso(state.start), "stop", iso(state.stop))
        while now_ist() < state.start and not stop_event.is_set():
            sleep_for = min(30.0, max(0.5, (state.start - now_ist()).total_seconds()))
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=sleep_for)
            except asyncio.TimeoutError:
                pass

    attempt = 0
    while not stop_event.is_set() and now_ist() < state.stop:
        opened_mono = None
        try:
            await stream_once(state, stop_event)
            opened_mono = state.conn_opened_mono
            if stop_event.is_set() or now_ist() >= state.stop:
                break
            state.connected = False
            state.disconnects += 1
            state.note_error("websocket closed before stop; reconnecting")
        except Exception as e:
            opened_mono = state.conn_opened_mono
            state.connected = False
            if stop_event.is_set() or now_ist() >= state.stop:
                break
            state.disconnects += 1
            state.note_error(f"stream error: {type(e).__name__}: {scrub(str(e))}")
        state.reconnects += 1
        # A connection that stayed healthy for a while resets the backoff.
        if opened_mono is not None and time.monotonic() - opened_mono >= HEALTHY_CONNECTION_S:
            attempt = 0
        sleep_for = backoff_for(attempt)
        attempt += 1
        # never sleep past the stop time
        sleep_for = max(0.0, min(sleep_for, (state.stop - now_ist()).total_seconds()))
        state.state = "reconnecting"
        state.write_status()
        log("reconnect in", round(sleep_for, 1), "s")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=sleep_for)
        except asyncio.TimeoutError:
            pass

    state.connected = False
    if state.holiday is None:
        state.state = "stopped"
    # final board: only if the 15:30 board is missing and we are past 15:30
    n = now_ist()
    if (
        state.holiday is None
        and n.date().isoformat() == state.session
        and BOARD_END <= n.time() <= dt.time(15, 45)
        and (state.live_msgs + state.prior_live_msgs) > 0
    ):
        state.write_board_if_due(n, force=True)
    state.write_status()
    state.writer.close()
    if not clock_task.done():
        clock_task.cancel()
    log("session stopped, ticks", state.tick_count, "msgs", state.msgs,
        "live msgs", state.live_msgs, "boards", len(state.board_minutes_written))


def sessions_root() -> Path:
    d = ROOT / SESSIONS_DIRNAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def session_times(session: str, start: str, stop: str) -> tuple[dt.datetime, dt.datetime, Path]:
    day = dt.date.fromisoformat(session)
    def _t(s: str) -> dt.time:
        parts = [int(x) for x in s.split(":")]
        while len(parts) < 3:
            parts.append(0)
        return dt.time(*parts[:3])
    start_dt = dt.datetime.combine(day, _t(start), tzinfo=IST)
    stop_dt = dt.datetime.combine(day, _t(stop), tzinfo=IST)
    sdir = sessions_root() / session
    (sdir / "ticks").mkdir(parents=True, exist_ok=True)
    (sdir / "board").mkdir(parents=True, exist_ok=True)
    return start_dt, stop_dt, sdir


def write_pid(sdir: Path) -> None:
    pid = str(os.getpid())
    atomic_write(sdir / "recorder.pid", pid + "\n")
    atomic_write(ROOT / "recorder.pid", pid + "\n")


def maybe_summarize(session: str) -> None:
    try:
        from summarize import write_summary
        path = write_summary(session)
        log("summary written", path)
    except Exception as e:
        log("summary failed:", scrub(str(e)))
        log(scrub(traceback.format_exc()))


# ---------------------------------------------------------------------------
# Self-test (market may be closed)
# ---------------------------------------------------------------------------

async def selftest(seconds: int = 12) -> dict:
    uni = load_universe()
    result = {
        "auth": None,
        "connect": None,
        "subscribe": None,
        "messages": 0,
        "decoded": 0,
        "ticks": 0,
        "types": [],
        "sample_keys": [],
        "errors": [],
    }
    try:
        uri = authorize_feed()
        result["auth"] = "ok " + safe_url(uri)
        log("selftest authorized", safe_url(uri))
    except Exception as e:
        result["auth"] = "FAIL " + scrub(str(e))
        result["errors"].append(scrub(str(e)))
        return result

    ssl_ctx = ssl.create_default_context()
    import websockets
    try:
        async with websockets.connect(
            uri, ssl=ssl_ctx, ping_interval=20, ping_timeout=20, open_timeout=30, max_size=8 * 1024 * 1024
        ) as ws:
            result["connect"] = "ok"
            log("selftest websocket open")
            keys = uni["subscribe_keys"]
            await subscribe(ws, keys)
            result["subscribe"] = f"ok {len(keys)} keys"
            deadline = time.monotonic() + seconds
            types = set()
            sample_keys = []
            while time.monotonic() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue
                result["messages"] += 1
                if isinstance(raw, str):
                    raw = raw.encode("utf-8")
                try:
                    fr = pb.FeedResponse()
                    fr.ParseFromString(raw)
                    result["decoded"] += 1
                    types.add(str(fr.type))
                    for k in list(fr.feeds.keys())[:5]:
                        if k not in sample_keys:
                            sample_keys.append(k)
                    result["ticks"] += len(fr.feeds)
                except Exception as e:
                    result["errors"].append("decode " + scrub(str(e)))
            result["types"] = sorted(types)
            result["sample_keys"] = sample_keys[:8]
            log(
                "selftest received",
                result["messages"],
                "messages,",
                result["decoded"],
                "decoded,",
                result["ticks"],
                "feeds",
            )
    except Exception as e:
        result["connect"] = result.get("connect") or "FAIL"
        result["errors"].append(scrub(str(e)))
        log("selftest stream error", scrub(str(e)))
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def cmd_write_prev_ohlc(session: str) -> None:
    if session in ("", "auto", None):
        session = now_ist().date().isoformat()
    publish_prev_ohlc(dt.date.fromisoformat(session))


def cmd_fetch_prev_ohlc(session: str) -> None:
    """Download daily candles through the previous trading day and write prev_ohlc.json.

    Uses UPSTOX_ANALYTICS_TOKEN from the environment. The value is never printed.
    Also rewrites adr.json and creates cache/daily. Does not rewrite universe.json.
    """
    if session in ("", "auto", None):
        session = now_ist().date().isoformat()
    day = dt.date.fromisoformat(session)
    prev = previous_trading_day(day)
    uni = load_universe()
    log("fetch-prev-ohlc session", day.isoformat(), "daily bars through", prev.isoformat(), "symbols", len(uni.get("instruments") or []))
    prepare_adr(uni, prev, for_session=day)


def cmd_prepare(session: str) -> None:
    day = dt.date.fromisoformat(session)
    # ADR as-of is the last completed session relative to *tomorrow* if we
    # prepare the night before, i.e. today when preparing for tomorrow.
    asof = now_ist().date()
    if asof >= day:
        asof = day  # same-day rerun still uses that calendar date
    # If we are preparing tonight for tomorrow, asof is today (last close).
    if now_ist().date() == day - dt.timedelta(days=1):
        asof = now_ist().date()
    log("prepare session", session, "history asof", asof.isoformat())
    uni = build_universe(day)
    adr = prepare_adr(uni, asof, for_session=day)
    replay_last_session(uni, adr)


def previous_trading_day(day: dt.date) -> dt.date:
    d = day - dt.timedelta(days=1)
    while known_holiday(d):
        d -= dt.timedelta(days=1)
    return d


def refresh_baseline(session_day: dt.date) -> None:
    """Before the open: refresh the universe (current-month futures) and the
    50-day ADR / previous-day futures OI, using data up to the previous trading day.
    On any failure keep the existing files."""
    prev = previous_trading_day(session_day)
    try:
        adr = json.loads((ROOT / "adr.json").read_text()) if (ROOT / "adr.json").exists() else {}
    except Exception:
        adr = {}
    from prev_ohlc import baseline_is_current
    if (ROOT / "universe.json").exists() and baseline_is_current(adr.get("asof"), prev.isoformat(), _saved_prev_ohlc()):
        log("baseline already current, asof", prev.isoformat())
        return
    log("refreshing baseline for", session_day.isoformat(), "using history up to", prev.isoformat())
    try:
        uni = build_universe(session_day)
    except Exception as e:
        log("universe refresh failed, keeping existing:", scrub(str(e)))
        uni = load_universe()
    try:
        prepare_adr(uni, prev, for_session=session_day)
    except Exception as e:
        log("ADR refresh failed, keeping existing:", scrub(str(e)))


def cmd_run(session: str, start: str, stop: str, refresh: bool = True) -> int:
    if session in ("", "auto", None):
        session = now_ist().date().isoformat()
    session_day = dt.date.fromisoformat(session)
    start_dt, stop_dt, sdir = session_times(session, start, stop)
    LOG.path = sdir / "recorder.log"
    write_pid(sdir)
    log("recorder start pid", os.getpid(), "session", session, "start", iso(start_dt), "stop", iso(stop_dt))
    sd_notify("READY=1")

    why = known_holiday(session_day)
    if why:
        log(f"{session} is a {why}; exiting quietly")
        atomic_json(sdir / "status.json", {"session": session, "state": "holiday", "reason": why, "asof": iso()})
        return 0
    if now_ist() >= stop_dt:
        log("stop time", iso(stop_dt), "already passed; exiting quietly")
        return 0

    cleanup_old_sessions()
    if refresh and now_ist() < dt.datetime.combine(session_day, MARKET_OPEN, tzinfo=IST):
        refresh_baseline(session_day)
    elif refresh:
        log("started after 09:15; skipping baseline refresh to avoid delaying the feed")

    uni = load_universe()
    adr = load_adr()
    state = SessionState(uni, adr, sdir, session, start_dt, stop_dt)
    state.write_status()
    try:
        asyncio.run(run_session(state))
    finally:
        state.writer.close()
        state.write_status()
        if state.holiday is None and state.tick_count > 0:
            maybe_summarize(session)
        elif state.holiday is not None:
            log("no summary: holiday / exchange closed")
    return 0


def cmd_selftest() -> None:
    LOG.path = ROOT / "selftest" / "selftest.log"
    session = "2026-12-04"
    if not (ROOT / "universe.json").exists() or not (ROOT / "adr.json").exists():
        cmd_prepare(session)
    uni = load_universe()
    adr = load_adr()
    replay = json.loads((ROOT / "replay_board.json").read_text()) if (ROOT / "replay_board.json").exists() else {}
    result = asyncio.run(selftest(seconds=15))
    out = {
        "generated": iso(),
        "universe_symbols": uni["n_symbols"],
        "universe_keys": uni["n_keys"],
        "missing_eq": uni["missing_eq"],
        "missing_fut": uni["missing_fut"],
        "adr_n": adr["n"],
        "adr_asof": adr["asof"],
        "adr_errors": len(adr.get("errors") or []),
        "websocket": result,
        "replay_picks_bull": replay.get("picks_bull"),
        "replay_picks_bear": replay.get("picks_bear"),
        "replay_n_ranked": replay.get("n_ranked"),
        "replay_n_choppy": replay.get("n_choppy"),
    }
    atomic_json(ROOT / "selftest" / "result.json", out)
    log("selftest written", ROOT / "selftest" / "result.json")
    # human summary, no secrets
    print("SELFTEST")
    print("  universe:", uni["n_symbols"], "stocks,", uni["n_keys"], "keys")
    print("  missing cash map:", len(uni["missing_eq"]), "missing fut:", len(uni["missing_fut"]))
    print("  ADR asof", adr["asof"], "n", adr["n"], "errors", len(adr.get("errors") or []))
    print("  auth:", result.get("auth"))
    print("  connect:", result.get("connect"))
    print("  subscribe:", result.get("subscribe"))
    print("  messages:", result.get("messages"), "decoded:", result.get("decoded"), "feeds:", result.get("ticks"))
    print("  types:", result.get("types"))
    if result.get("errors"):
        print("  errors:", "; ".join(result["errors"])[:400])
    if replay:
        print("  replay ranked", replay.get("n_ranked"), "choppy", replay.get("n_choppy"))
        print("  replay bull:", ", ".join(x["symbol"] for x in (replay.get("picks_bull") or [])))
        print("  replay bear:", ", ".join(x["symbol"] for x in (replay.get("picks_bear") or [])))


def main() -> None:
    ap = argparse.ArgumentParser(description="NSE live-feed recorder")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("--session", default="auto")
    w = sub.add_parser("write-prev-ohlc", help="write prev_ohlc.json from cache/daily; does not call Upstox")
    w.add_argument("--session", default="auto")
    f = sub.add_parser("fetch-prev-ohlc", help="download daily candles and write prev_ohlc.json; token from the environment, never printed")
    f.add_argument("--session", default="auto")
    r = sub.add_parser("run")
    r.add_argument("--session", default="auto", help="YYYY-MM-DD or auto (= today IST)")
    r.add_argument("--start", default=DEFAULT_START)
    r.add_argument("--stop", default=DEFAULT_STOP)
    r.add_argument("--no-refresh", action="store_true", help="skip the morning universe/ADR refresh")
    sub.add_parser("selftest")
    st = sub.add_parser("status")
    args = ap.parse_args()
    if args.cmd == "prepare":
        cmd_prepare(args.session)
    elif args.cmd == "write-prev-ohlc":
        cmd_write_prev_ohlc(args.session)
    elif args.cmd == "fetch-prev-ohlc":
        cmd_fetch_prev_ohlc(args.session)
    elif args.cmd == "run":
        raise SystemExit(cmd_run(args.session, args.start, args.stop, refresh=not args.no_refresh))
    elif args.cmd == "selftest":
        cmd_selftest()
    elif args.cmd == "status":
        pth = ROOT / "status.json"
        if pth.exists():
            print(pth.read_text())
        else:
            print("no status.json yet")


if __name__ == "__main__":
    main()
