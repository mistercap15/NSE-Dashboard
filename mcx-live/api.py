"""FastAPI control plane for MCX GOLDM/SILVERM T2-B1.

Bearer MCX_API_SECRET on /api/mcx/*. /api/health is open.
OAuth login/callback live under /auth/upstox/.
"""
from __future__ import annotations

import datetime as dt
import hmac
import json
import os
from typing import Optional
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from db import (
    audit, default_kv, kv_get, kv_set, list_trades, plans_for, session, trade_summary,
)
from feed import now_ist
from guards import live_enabled, refuse_live_reason
from tokens import (
    exchange_code, load_token, login_start_url, mobile_return, oauth_login_url,
    sign_login_ticket, store_token, token_status, verify_login_ticket,
)
from upstox_broker import UpstoxBroker
from worker import kill_switch, run_tick

app = FastAPI(title="MCX T2-B1", version="1.0", docs_url=None, redoc_url=None, openapi_url=None)


def _secret() -> str:
    return os.environ.get("MCX_API_SECRET") or ""


def require_bearer(authorization: Optional[str] = Header(default=None)):
    expected = _secret()
    if not expected:
        raise HTTPException(status_code=503, detail="MCX_API_SECRET is not configured")
    got = ""
    if authorization and authorization.lower().startswith("bearer "):
        got = authorization.split(" ", 1)[1].strip()
    if not got or not hmac.compare_digest(got, expected):
        raise HTTPException(status_code=401, detail="unauthorized")
    return True


class ModeBody(BaseModel):
    mode: str
    confirm_live: bool = False


class ArmBody(BaseModel):
    armed: bool


class KillBody(BaseModel):
    confirm: bool = False


def _bool_kv(v, default=False) -> bool:
    if v is None:
        return default
    return str(v) in ("1", "true", "True", "yes")


def _probe_mcx(conn) -> bool:
    token, _ = load_token(conn)
    if not token:
        return False
    cached = kv_get(conn, "mcx_orders_probe")
    cached_at = kv_get(conn, "mcx_orders_probe_at")
    if cached is not None and cached_at:
        try:
            age = (now_ist() - dt.datetime.fromisoformat(cached_at)).total_seconds()
            if age < 300:
                return cached in ("1", "true", "True")
        except ValueError:
            pass
    # Need an instrument key from today's plans if present.
    row = conn.execute(
        "SELECT instrument_key FROM daily_plans WHERE instrument_key IS NOT NULL ORDER BY updated_at DESC LIMIT 1"
    ).fetchone()
    ikey = row["instrument_key"] if row else None
    if not ikey:
        return False
    result = UpstoxBroker(token).probe_mcx_orders(ikey)
    enabled = bool(result.get("mcx_orders_enabled"))
    kv_set(conn, "mcx_orders_probe", "1" if enabled else "0")
    kv_set(conn, "mcx_orders_probe_at", now_ist().isoformat())
    kv_set(conn, "mcx_orders_probe_detail", result)
    return enabled


def build_status(conn) -> dict:
    default_kv(conn)
    mode = kv_get(conn, "mode", "PAPER") or "PAPER"
    armed = _bool_kv(kv_get(conn, "armed", "1"), True)
    session_date = kv_get(conn, "session_date") or now_ist().date().isoformat()
    last_tick = kv_get(conn, "last_tick_at") or None
    token, meta = load_token(conn)
    tok = token_status(conn)
    try:
        tok["mcx_orders_enabled"] = _probe_mcx(conn) if token else False
    except Exception:
        tok["mcx_orders_enabled"] = False
    tok["connected"] = bool(token)
    tok["expires_at"] = meta.get("expires_at") if token else None
    tok["login_url"] = login_start_url()
    live_ready = bool(token) and live_enabled() and bool(tok["mcx_orders_enabled"])
    ideas = []
    for p in plans_for(conn, session_date):
        ideas.append(dict(
            symbol=p["symbol"],
            contract=p["contract"],
            bias=p["bias"],
            status=p["status"],
            trigger_price=p["trigger_price"],
            stop_price=p["stop_price"],
            be_price=p["be_price"],
            target_price=p["target_price"],
            atr14=p["atr14"],
            ltp=p["ltp"],
            open_position=p["open_position"],
        ))
    # Always show both symbols even before the first worker tick.
    have = {i["symbol"] for i in ideas}
    for sym in ("GOLDM", "SILVERM"):
        if sym not in have:
            ideas.append(dict(
                symbol=sym, contract=None, bias=None, status="pending",
                trigger_price=None, stop_price=None, be_price=None, target_price=None,
                atr14=None, ltp=None, open_position=None,
            ))
    ideas.sort(key=lambda x: x["symbol"])
    summary_mode = mode if mode in ("PAPER", "LIVE") else "PAPER"
    summary = trade_summary(conn, summary_mode, now_ist().date().isoformat())
    return dict(
        mode=mode,
        armed=armed,
        live_ready=live_ready,
        upstox_token=tok,
        session_date=session_date,
        last_tick_at=last_tick or None,
        ideas=ideas,
        summary=summary,
    )


@app.get("/api/health")
def health():
    return dict(ok=True, service="mcx-live", time=now_ist().isoformat())


@app.get("/api/mcx/status")
def status(_auth=Depends(require_bearer)):
    with session(exclusive=True) as conn:
        # First boot: populate ideas if the worker has not ticked yet.
        n = conn.execute("SELECT COUNT(*) AS n FROM daily_plans").fetchone()["n"]
    if n == 0:
        try:
            run_tick(fetch=bool(os.environ.get("UPSTOX_ANALYTICS_TOKEN")))
        except Exception:
            pass
    with session(exclusive=True) as conn:
        return build_status(conn)


@app.get("/api/mcx/trades")
def trades(
    symbol: str = Query(default="ALL"),
    mode: Optional[str] = Query(default=None),
    _auth=Depends(require_bearer),
):
    symbol = (symbol or "ALL").upper()
    if symbol not in ("ALL", "GOLDM", "SILVERM"):
        raise HTTPException(status_code=400, detail="symbol must be ALL|GOLDM|SILVERM")
    if mode is not None:
        mode = mode.upper()
        if mode not in ("PAPER", "LIVE"):
            raise HTTPException(status_code=400, detail="mode must be PAPER|LIVE")
    with session(exclusive=False) as conn:
        rows = list_trades(conn, symbol=symbol, mode=mode)
    out = []
    for r in rows:
        out.append(dict(
            id=r["id"], session_date=r["session_date"], symbol=r["symbol"],
            contract=r["contract"], mode=r["mode"], side=r["side"], lots=r["lots"],
            entry_price=r["entry_price"], exit_price=r["exit_price"],
            stop_price=r["stop_price"], target_price=r["target_price"],
            exit_reason=r["exit_reason"], gross_pnl=r["gross_pnl"], costs=r["costs"],
            net_pnl=r["net_pnl"], entered_at=r["entered_at"], exited_at=r["exited_at"],
        ))
    return dict(trades=out)


@app.post("/api/mcx/mode")
def set_mode(body: ModeBody, _auth=Depends(require_bearer)):
    mode = (body.mode or "").upper()
    if mode not in ("OFF", "PAPER", "LIVE"):
        raise HTTPException(status_code=400, detail="mode must be OFF|PAPER|LIVE")
    with session(exclusive=True) as conn:
        default_kv(conn)
        token, _ = load_token(conn)
        if mode == "LIVE":
            reason = refuse_live_reason(
                confirm_live=bool(body.confirm_live),
                token_ok=bool(token),
                live_flag=live_enabled(),
            )
            if reason:
                audit(conn, "mode_live_refused", reason)
                raise HTTPException(status_code=403, detail=reason)
        prev = kv_get(conn, "mode", "PAPER")
        kv_set(conn, "mode", mode)
        audit(conn, "mode", dict(from_mode=prev, to=mode, confirm_live=body.confirm_live))
        return dict(ok=True, mode=mode)


@app.post("/api/mcx/arm")
def arm(body: ArmBody, _auth=Depends(require_bearer)):
    with session(exclusive=True) as conn:
        default_kv(conn)
        kv_set(conn, "armed", "1" if body.armed else "0")
        audit(conn, "arm", dict(armed=bool(body.armed)))
        return dict(ok=True, armed=bool(body.armed), mode=kv_get(conn, "mode", "PAPER"))


@app.post("/api/mcx/kill")
def kill(body: KillBody, _auth=Depends(require_bearer)):
    if not body.confirm:
        raise HTTPException(status_code=400, detail="kill requires confirm: true")
    with session(exclusive=True) as conn:
        default_kv(conn)
        mode = kv_get(conn, "mode", "PAPER") or "PAPER"
        token, _ = load_token(conn)
        broker = UpstoxBroker(token) if (mode == "LIVE" and token) else None
        result = kill_switch(conn, broker, mode)
        return dict(ok=True, **result)


@app.get("/auth/upstox/login")
def upstox_login(ticket: Optional[str] = None, authorization: Optional[str] = Header(default=None)):
    ok = verify_login_ticket(ticket)
    if not ok and authorization and authorization.lower().startswith("bearer "):
        got = authorization.split(" ", 1)[1].strip()
        ok = bool(_secret()) and hmac.compare_digest(got, _secret())
    if not ok:
        raise HTTPException(status_code=401, detail="login ticket missing or expired")
    if not os.environ.get("MCX_UPSTOX_API_KEY") or not os.environ.get("MCX_UPSTOX_REDIRECT_URI"):
        raise HTTPException(status_code=503, detail="Upstox trading app is not configured")
    state = sign_login_ticket(ttl_s=600)
    return RedirectResponse(oauth_login_url(state), status_code=302)


@app.get("/auth/upstox/callback")
def upstox_callback(code: Optional[str] = None, error: Optional[str] = None, state: Optional[str] = None):
    dest = mobile_return()
    if error:
        return RedirectResponse(f"{dest}?{urlencode({'error': error})}", status_code=302)
    if not code:
        return RedirectResponse(f"{dest}?{urlencode({'error': 'No auth code received'})}", status_code=302)
    if not verify_login_ticket(state):
        return RedirectResponse(f"{dest}?{urlencode({'error': 'OAuth state expired'})}", status_code=302)
    try:
        data = exchange_code(code)
        with session(exclusive=True) as conn:
            default_kv(conn)
            meta = store_token(conn, data["access_token"], extra={k: data.get(k) for k in ("expires_in", "user_id")})
            audit(conn, "upstox_login", dict(expires_at=meta.get("expires_at")))
        return RedirectResponse(f"{dest}?{urlencode({'ok': '1'})}", status_code=302)
    except Exception as e:
        return RedirectResponse(f"{dest}?{urlencode({'error': str(e)})}", status_code=302)


@app.exception_handler(HTTPException)
async def http_exc(_request: Request, exc: HTTPException):
    detail = exc.detail
    if isinstance(detail, str):
        body = {"error": detail}
    else:
        body = {"error": detail}
    return JSONResponse(body, status_code=exc.status_code)
