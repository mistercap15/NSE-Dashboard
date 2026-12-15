"""Live Board API (read-only).

GET /api/health
GET /api/board            [?replay=YYYY-MM-DD&t=HH:MM]
GET /api/board/flow       [?replay=YYYY-MM-DD&t=HH:MM&step=1]
GET /api/symbol/{sym}     [?replay=YYYY-MM-DD&t=HH:MM]
GET /api/actions          [?replay=YYYY-MM-DD&t=HH:MM]
GET /api/stream           [?replay=YYYY-MM-DD&t=HH:MM]   Server-Sent Events
GET /api/smc              [?tf=15m|1h|1d]                reads data/scan/smc_<tf>.json
GET /api/patterns         [?tf=15m|1h|1d]                reads data/scan/patterns_<tf>.json

Auth: optional. When LIVEBOARD_KEY is unset every request is allowed
(production runs this way). When it is set, send header X-Board-Key
(or Authorization: Bearer <key>).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import gzip
import hmac
import json
import os
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from .engine import IST, market_state, now_ist, r2, rank_rows, split_sides, with_rank
from .sources import LiveSource, ReplaySource
from .zones.prevday import load_prev_book
from .edge import build_edge
from .papertest import load_scorecard
from .zones.actions import actions_feed
from .zones.service import zone_board, zone_symbol
from .zones.signals import feed as signal_feed, clear_pack_cache
from .scan.job import TFS, read_scan
from .tracker import Tracker

LIVEFEED_ROOT = Path(os.environ.get("LIVEFEED_ROOT", "/opt/livefeed"))
DATA_ROOT = Path(os.environ.get("LIVEBOARD_DATA", Path(__file__).resolve().parent.parent / "data"))
BOARD_KEY = os.environ.get("LIVEBOARD_KEY", "")
DEFAULT_REPLAY = os.environ.get("LIVEBOARD_DEFAULT_REPLAY", "")  # e.g. 2026-12-04 for weekend demo
CORS_ORIGINS = [o.strip() for o in os.environ.get("LIVEBOARD_CORS", "*").split(",") if o.strip()]
STREAM_EVERY_S = 5

TRACKER_ENABLED = os.environ.get("LIVEBOARD_TRACKER", "1") != "0"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(tracker.loop()) if TRACKER_ENABLED else None
    try:
        yield
    finally:
        if task:
            task.cancel()


app = FastAPI(title="Dalal Live Board API", version="1.0", docs_url=None, redoc_url=None, openapi_url=None,
              lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1024)
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["Content-Encoding"],
)


def _load_json(p: Path) -> dict:
    try:
        return json.loads(p.read_text())
    except Exception:
        return {}


UNIVERSE = _load_json(LIVEFEED_ROOT / "universe.json")
SECTORS = _load_json(DATA_ROOT / "sectors.json")
_adr_cache = {"mtime": None, "data": {}}
_replay_cache: dict[str, ReplaySource] = {}
_live_sources: dict[str, LiveSource] = {}


def adr_data() -> dict:
    p = LIVEFEED_ROOT / "adr.json"
    try:
        m = p.stat().st_mtime
    except FileNotFoundError:
        return {}
    if m != _adr_cache["mtime"]:
        _adr_cache["data"] = _load_json(p)
        _adr_cache["mtime"] = m
    return _adr_cache["data"]


def replay_source(day: str) -> ReplaySource:
    if day not in _replay_cache:
        p = DATA_ROOT / "replay" / day / "replay.json"
        if not p.exists():
            raise HTTPException(status_code=404, detail=f"no replay data for {day}")
        _replay_cache[day] = ReplaySource(p)
    return _replay_cache[day]


def live_source(session: str) -> LiveSource:
    if session not in _live_sources:
        _live_sources[session] = LiveSource(LIVEFEED_ROOT, session, UNIVERSE, adr_data())
    src = _live_sources[session]
    src.adr = adr_data()
    return src


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

OPEN_PATHS = {"/api/health"}


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    if not BOARD_KEY or request.method == "OPTIONS" or request.url.path in OPEN_PATHS:
        return await call_next(request)
    key = request.headers.get("x-board-key") or ""
    auth = request.headers.get("authorization") or ""
    if not key and auth.lower().startswith("bearer "):
        key = auth[7:].strip()
    if not key or not hmac.compare_digest(key, BOARD_KEY):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return await call_next(request)


# ---------------------------------------------------------------------------
# Source selection
# ---------------------------------------------------------------------------

def pick_source(replay: str | None):
    """Return (source, mode, session_date)."""
    today = now_ist().date().isoformat()
    if replay:
        replay_file = DATA_ROOT / "replay" / replay / "replay.json"
        if replay_file.exists():
            return replay_source(replay), "replay", replay
        # Today (and any day the recorder has written) lives in bars_1m, not replay.json.
        recorded = live_source(replay)
        if recorded.bars_path().exists() or (replay == today and recorded.has_data()):
            return recorded, "replay", replay
        raise HTTPException(status_code=404, detail=f"no replay data for {replay}")
    live = live_source(today)
    if live.has_data():
        return live, "live", today
    # No live data for today: serve the newest completed session we have, either the
    # recorder's last live/state.json (a previous trading day) or a replay dataset.
    cands: list[tuple[str, str]] = []
    st = _load_json(LIVEFEED_ROOT / "live" / "state.json")
    if st.get("session") and st.get("symbols"):
        cands.append((st["session"], "live_file"))
    for p in (DATA_ROOT / "replay").glob("*"):
        if (p / "replay.json").exists():
            cands.append((p.name, "replay"))
    if DEFAULT_REPLAY and (DATA_ROOT / "replay" / DEFAULT_REPLAY / "replay.json").exists():
        cands.append((DEFAULT_REPLAY, "replay"))
    if not cands:
        raise HTTPException(status_code=503, detail="no data yet")
    day, kind = max(cands, key=lambda c: (c[0], c[1] == "live_file"))
    if kind == "live_file":
        return live_source(day), "live", day
    return replay_source(day), "replay", day


def state_for(source, mode: str) -> str:
    if mode == "replay":
        return "closed"
    return market_state(now_ist())


def asof_iso(session: str, minute: str | None, live_asof: str | None = None) -> str:
    if minute:
        return f"{session}T{minute}:00+05:30"
    return live_asof or now_ist().isoformat(timespec="seconds")


# ---------------------------------------------------------------------------
# Payloads
# ---------------------------------------------------------------------------

def build_board(replay: str | None, t: str | None) -> dict:
    src, mode, session = pick_source(replay)
    if mode == "replay":
        frame, idx, minute = src.frame(t)
        asof = asof_iso(session, minute)
    else:
        frame, idx, live_asof = src.frame()
        minute = None
        asof = live_asof
    ranked, chopped, skipped = rank_rows(frame, SECTORS)
    bull, bear = split_sides(ranked, 20)
    return {
        "asof": asof,
        "session": session,
        "mode": mode,
        "market_state": state_for(src, mode),
        "replay_time": minute,
        "updated_at": minute if mode == "replay" else (asof.split("T")[1][:5] if isinstance(asof, str) and "T" in asof else None),
        "indices": {
            "nifty": idx.get("NIFTY"),
            "banknifty": idx.get("BANKNIFTY"),
        },
        "counts": {
            "universe": len(frame),
            "ranked": len(ranked),
            "bullish": len(bull),
            "bearish": len(bear),
            "choppy": len(chopped),
            "skipped": len(skipped),
        },
        "picks": {"bullish": with_rank(bull[:3]), "bearish": with_rank(bear[:3])},
        "bullish": with_rank(bull),
        "bearish": with_rank(bear),
        "choppy_count": len(chopped),
    }


def build_flow(replay: str | None, t: str | None, step: int) -> dict:
    src, mode, session = pick_source(replay)
    step = max(1, min(int(step or 1), 15))
    if mode == "replay":
        frame, _, minute = src.frame(t)
        mins, paths = src.paths(t)
    else:
        frame, _, _ = src.frame()
        mins, paths = src.paths()
        minute = mins[-1] if mins else None
    ranked, chopped, _ = rank_rows(frame, SECTORS)
    bull, bear = split_sides(ranked, 20)
    bull_set = {r["symbol"] for r in bull}
    bear_set = {r["symbol"] for r in bear}
    chop_set = {r["symbol"] for r in chopped}
    strength = {r["symbol"]: r["strength"] for r in ranked + chopped}
    sel = list(range(0, len(mins), step))
    if mins and sel[-1] != len(mins) - 1:
        sel.append(len(mins) - 1)
    series = []
    for sym in frame:
        p = paths.get(sym) or []
        side = "bullish" if sym in bull_set else ("bearish" if sym in bear_set else None)
        series.append({
            "s": sym,
            "p": [p[i] if i < len(p) else None for i in sel],
            "side": side,
            "top20": side is not None,
            "choppy": sym in chop_set,
            "strength": strength.get(sym),
        })
    return {
        "asof": asof_iso(session, minute) if mode == "replay" else now_ist().isoformat(timespec="seconds"),
        "session": session,
        "mode": mode,
        "market_state": state_for(src, mode),
        "unit": "pct_from_open",
        "step_minutes": step,
        "minutes": [mins[i] for i in sel],
        "funnel": {"universe": len(frame), "shortlist": len(bull) + len(bear)},
        "series": series,
    }


def build_symbol(sym: str, replay: str | None, t: str | None) -> dict:
    sym = sym.upper()
    src, mode, session = pick_source(replay)
    if mode == "replay":
        frame, _, minute = src.frame(t)
    else:
        frame, _, _ = src.frame()
        minute = None
    if sym not in frame:
        raise HTTPException(status_code=404, detail=f"unknown symbol {sym}")
    ranked, chopped, skipped = rank_rows(frame, SECTORS)
    row = next((r for r in ranked + chopped if r["symbol"] == sym), None)
    bull, bear = split_sides(ranked, 20)
    side = None
    rank = None
    for i, r in enumerate(bull, 1):
        if r["symbol"] == sym:
            side, rank = "bullish", i
    for i, r in enumerate(bear, 1):
        if r["symbol"] == sym:
            side, rank = "bearish", i
    candles = src.candles_5m(sym, t if mode == "replay" else None)
    s = frame[sym]
    return {
        "symbol": sym,
        "sector": SECTORS.get(sym),
        "asof": asof_iso(session, minute) if mode == "replay" else now_ist().isoformat(timespec="seconds"),
        "session": session,
        "mode": mode,
        "market_state": state_for(src, mode),
        "replay_time": minute if mode == "replay" else None,
        "quote": row,
        "board_side": side,
        "board_rank": rank,
        "vwap": r2(s.get("atp")),
        "day_high": r2(s.get("high")),
        "day_low": r2(s.get("low")),
        "day_open": r2(s.get("open")),
        "prev_close": r2(s.get("prev_close")),
        "oi": s.get("oi"),
        "prev_oi": s.get("prev_oi"),
        "oi_chg": (s["oi"] - s["prev_oi"]) if (s.get("oi") is not None and s.get("prev_oi") is not None) else None,
        "fut_ltp": r2(s.get("fut_ltp")),
        "fut_premium": r2(s["fut_ltp"] - s["ltp"]) if (s.get("fut_ltp") is not None and s.get("ltp") is not None) else None,
        "candles_5m": candles,
        "tradingview": f"https://www.tradingview.com/chart/?symbol=NSE:{sym.replace('&', '_')}&interval=5",
    }


tracker = Tracker(
    now=now_ist,
    live_source=live_source,
    feed=signal_feed,
    prev_book=lambda session: load_prev_book(LIVEFEED_ROOT, session),
    clear_cache=clear_pack_cache,
    data_root=DATA_ROOT,
)


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.get("/api/health")
def health():
    today = now_ist().date().isoformat()
    live = live_source(today)
    st = live.state()
    replays = sorted(p.name for p in (DATA_ROOT / "replay").glob("*") if (p / "replay.json").exists())
    return {
        "ok": True,
        "time": now_ist().isoformat(timespec="seconds"),
        "market_state": market_state(now_ist()),
        "live_state_present": live.has_data(),
        "live_state_asof": st.get("asof"),
        "recorder_state": st.get("recorder_state"),
        "recorder_connected": st.get("connected"),
        "replays": replays,
        "default_replay": DEFAULT_REPLAY or None,
        "auth_configured": bool(BOARD_KEY),
        "papertest_tracker": dict(tracker.status, enabled=TRACKER_ENABLED),
    }


@app.get("/api/board")
def board(replay: str | None = Query(None), t: str | None = Query(None)):
    return build_board(replay, t)


@app.get("/api/board/flow")
def flow(replay: str | None = Query(None), t: str | None = Query(None), step: int = Query(1)):
    return build_flow(replay, t, step)


@app.get("/api/symbol/{sym}")
def symbol(sym: str, replay: str | None = Query(None), t: str | None = Query(None)):
    return build_symbol(sym, replay, t)


def _check_tf(tf: str):
    if tf != "5m":
        raise HTTPException(status_code=400, detail="only tf=5m is supported")


def _scan_tf(tf: str) -> str:
    tf = (tf or "15m").lower()
    if tf not in TFS:
        raise HTTPException(status_code=400, detail="tf must be 15m, 1h, or 1d")
    return tf


def _empty_smc(tf: str) -> dict:
    return {
        "version": 1, "asof": None, "tf": tf, "generated": None, "stale_after_min": 20,
        "universe": None, "counts": {"ready": 0, "watch": 0, "active": 0, "closed": 0},
        "setups": [], "reason": "No scan file yet. The timer writes data/scan/smc_<tf>.json.",
    }


def _empty_patterns(tf: str) -> dict:
    return {
        "asof": None, "tf": tf, "session_in_progress": None, "generated": None,
        "universe": None, "n_hits": 0, "hits": [], "stale": True,
        "reason": "No scan file yet. The timer writes data/scan/patterns_<tf>.json.",
    }


@app.get("/api/smc")
def smc(tf: str = Query("15m")):
    tf = _scan_tf(tf)
    body = read_scan(DATA_ROOT, "smc", tf)
    return body or _empty_smc(tf)


@app.get("/api/patterns")
def patterns(tf: str = Query("15m"), stage: str | None = Query(None), direction: str | None = Query(None)):
    tf = _scan_tf(tf)
    body = read_scan(DATA_ROOT, "patterns", tf) or _empty_patterns(tf)
    hits = list(body.get("hits") or [])
    if stage:
        hits = [h for h in hits if str(h.get("stage") or "").lower() == stage.lower()]
    if direction:
        hits = [h for h in hits if str(h.get("direction") or "").lower() == direction.lower()]
    if stage or direction:
        body = dict(body)
        body["hits"] = hits
        body["n_hits"] = len(hits)
        body["n_hits_total"] = len((read_scan(DATA_ROOT, "patterns", tf) or {}).get("hits") or [])
    return body


@app.get("/api/zones/board")
def zones_board(replay: str | None = Query(None), t: str | None = Query(None), tf: str = Query("5m")):
    _check_tf(tf)
    src, mode, session = pick_source(replay)
    clock = t if mode == "replay" else None
    return zone_board(src, mode, session, clock, SECTORS, adr_data(), book=load_prev_book(LIVEFEED_ROOT, session))


@app.get("/api/zones/{sym}")
def zones_for_symbol(sym: str, replay: str | None = Query(None), t: str | None = Query(None), tf: str = Query("5m")):
    _check_tf(tf)
    src, mode, session = pick_source(replay)
    clock = t if mode == "replay" else None
    payload = zone_symbol(src, mode, session, sym, clock, SECTORS, adr_data(), book=load_prev_book(LIVEFEED_ROOT, session))
    if payload is None:
        raise HTTPException(status_code=404, detail=f"unknown symbol {sym.upper()}")
    payload["market_state"] = state_for(src, mode)
    return payload


@app.get("/api/signals")
def signals(replay: str | None = Query(None), t: str | None = Query(None)):
    src, mode, session = pick_source(replay)
    clock = t if mode == "replay" else None
    return signal_feed(src, mode, session, clock, load_prev_book(LIVEFEED_ROOT, session), DATA_ROOT)


@app.get("/api/actions")
def actions(replay: str | None = Query(None), t: str | None = Query(None)):
    src, mode, session = pick_source(replay)
    clock = t if mode == "replay" else None
    return actions_feed(src, mode, session, clock, load_prev_book(LIVEFEED_ROOT, session), DATA_ROOT)


@app.get("/api/papertest")
def papertest():
    return load_scorecard(DATA_ROOT)


@app.get("/api/edge")
def edge(session: str | None = Query(None)):
    """Read-only path stats for paper-test fills. Does not write papertest files."""
    return build_edge(DATA_ROOT, LIVEFEED_ROOT, session=session, sectors=SECTORS)


@app.get("/api/stream")
async def stream(request: Request, replay: str | None = Query(None), t: str | None = Query(None)):
    async def gen():
        last = None
        ticks = 0
        while True:
            if await request.is_disconnected():
                break
            try:
                payload = build_board(replay, t)
                body = json.dumps(payload, separators=(",", ":"))
            except HTTPException as e:
                yield f"event: error\ndata: {json.dumps({'error': e.detail})}\n\n"
                break
            if body != last:
                yield f"event: board\ndata: {body}\n\n"
                last = body
            elif ticks % 3 == 0:
                yield ": keepalive\n\n"
            ticks += 1
            # replay is static: send once, then keepalive only
            await asyncio.sleep(STREAM_EVERY_S)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
