"""Daily Upstox trading-token custody. Fernet at rest in kv_state. Never logs the token."""
from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import os
import time
from urllib.parse import urlencode

import requests
from cryptography.fernet import Fernet, InvalidToken

from db import IST, kv_get, kv_set

AUTH_URL = "https://api.upstox.com/v2/login/authorization/dialog"
TOKEN_URL = "https://api.upstox.com/v2/login/authorization/token"
TOKEN_KEY = "upstox_trading_token"
META_KEY = "upstox_trading_meta"


def _fernet() -> Fernet:
    key = os.environ.get("MCX_FERNET_KEY") or ""
    if not key:
        raise RuntimeError("MCX_FERNET_KEY is not set")
    return Fernet(key.encode() if isinstance(key, str) else key)


def next_token_expiry(now: dt.datetime | None = None) -> dt.datetime:
    """Upstox OAuth tokens die at 03:30 IST."""
    now = now or dt.datetime.now(IST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=IST)
    else:
        now = now.astimezone(IST)
    expiry = now.replace(hour=3, minute=30, second=0, microsecond=0)
    if now >= expiry:
        expiry = expiry + dt.timedelta(days=1)
    return expiry


def encrypt_token(token: str) -> str:
    return _fernet().encrypt(token.encode()).decode()


def decrypt_token(blob: str) -> str | None:
    try:
        return _fernet().decrypt(blob.encode()).decode()
    except (InvalidToken, RuntimeError, ValueError):
        return None


def store_token(conn, token: str, extra: dict | None = None) -> dict:
    exp = next_token_expiry()
    meta = dict(expires_at=exp.isoformat(), stored_at=dt.datetime.now(IST).isoformat())
    if extra:
        meta.update({k: v for k, v in extra.items() if k != "access_token"})
    kv_set(conn, TOKEN_KEY, encrypt_token(token))
    kv_set(conn, META_KEY, meta)
    return meta


def load_token(conn) -> tuple[str | None, dict]:
    blob = kv_get(conn, TOKEN_KEY)
    meta_raw = kv_get(conn, META_KEY)
    meta = {}
    if meta_raw:
        try:
            meta = json.loads(meta_raw) if isinstance(meta_raw, str) else dict(meta_raw)
        except json.JSONDecodeError:
            meta = {}
    if not blob:
        return None, meta
    token = decrypt_token(blob)
    exp = meta.get("expires_at")
    if exp:
        try:
            if dt.datetime.fromisoformat(exp) <= dt.datetime.now(IST):
                return None, meta
        except ValueError:
            pass
    return token, meta


def token_status(conn) -> dict:
    token, meta = load_token(conn)
    return dict(
        connected=bool(token),
        expires_at=meta.get("expires_at") if token else None,
        mcx_orders_enabled=False,
        login_url=login_start_url(),
    )


def _secret() -> bytes:
    s = os.environ.get("MCX_API_SECRET") or "dev-insecure"
    return s.encode()


def sign_login_ticket(ttl_s: int = 600) -> str:
    exp = int(time.time()) + ttl_s
    msg = f"{exp}".encode()
    sig = hmac.new(_secret(), msg, hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def verify_login_ticket(ticket: str | None) -> bool:
    if not ticket or "." not in ticket:
        return False
    exp_s, sig = ticket.split(".", 1)
    try:
        exp = int(exp_s)
    except ValueError:
        return False
    if exp < int(time.time()):
        return False
    expect = hmac.new(_secret(), exp_s.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expect, sig)


def public_base() -> str:
    return (os.environ.get("MCX_PUBLIC_URL") or "").rstrip("/")


def login_start_url() -> str:
    ticket = sign_login_ticket()
    path = f"/auth/upstox/login?ticket={ticket}"
    base = public_base()
    return f"{base}{path}" if base else path


def oauth_login_url(state: str) -> str:
    params = dict(
        response_type="code",
        client_id=os.environ.get("MCX_UPSTOX_API_KEY") or "",
        redirect_uri=os.environ.get("MCX_UPSTOX_REDIRECT_URI") or "",
        state=state,
    )
    return f"{AUTH_URL}?{urlencode(params)}"


def exchange_code(code: str) -> dict:
    res = requests.post(
        TOKEN_URL,
        headers={"Accept": "application/json", "Content-Type": "application/x-www-form-urlencoded"},
        data=dict(
            code=code,
            client_id=os.environ.get("MCX_UPSTOX_API_KEY") or "",
            client_secret=os.environ.get("MCX_UPSTOX_API_SECRET") or "",
            redirect_uri=os.environ.get("MCX_UPSTOX_REDIRECT_URI") or "",
            grant_type="authorization_code",
        ),
        timeout=30,
    )
    if res.status_code != 200:
        raise RuntimeError(f"token exchange failed HTTP {res.status_code}")
    data = res.json()
    if not data.get("access_token"):
        raise RuntimeError("token exchange returned no access_token")
    return data


def mobile_return() -> str:
    return os.environ.get("MCX_MOBILE_RETURN") or "nserank://mcx/upstox"
