"""Live-ready Upstox v3 execution adapter for MCX GOLDM / SILVERM.

PAPER mode never instantiates order placement. LIVE uses:
  POST https://api-hft.upstox.com/v3/order/place
  PUT  https://api-hft.upstox.com/v3/order/modify
  DEL  https://api-hft.upstox.com/v3/order/cancel
  GET  https://api.upstox.com/v2/order/retrieve-all
  GET  https://api.upstox.com/v2/portfolio/short-term-positions

Commodity quantity is lots. Product I (intraday). Dry-run probe uses quantity 0
so a live order cannot rest on the book.
"""
from __future__ import annotations

import os
from typing import Any
from urllib.parse import quote

import requests

from guards import (
    ALLOWED_SYMBOLS,
    MAX_LOTS,
    GuardError,
    check_collar,
    check_lots,
    check_one_trade,
    check_stale_candle,
    check_symbol,
)

HFT = "https://api-hft.upstox.com"
V2 = "https://api.upstox.com"
MCX_DISABLED = "UDAPI1161"


class BrokerError(RuntimeError):
    def __init__(self, message: str, code: str | None = None, payload: Any = None):
        super().__init__(message)
        self.code = code
        self.payload = payload


def _error_code(payload: Any) -> str | None:
    if not isinstance(payload, dict):
        return None
    errs = payload.get("errors") or []
    if errs and isinstance(errs, list):
        return (errs[0] or {}).get("errorCode") or (errs[0] or {}).get("error_code")
    return payload.get("errorCode") or payload.get("error_code")


class UpstoxBroker:
    def __init__(self, token: str | None = None, session: requests.Session | None = None,
                 dry_run: bool = False):
        self.token = token
        self.session = session or requests.Session()
        self.dry_run = dry_run
        self.session.headers.update({"Accept": "application/json", "User-Agent": "mcx-live/1.0"})

    def _headers(self) -> dict:
        if not self.token:
            raise BrokerError("no Upstox trading token")
        return {"Authorization": "Bearer " + self.token, "Content-Type": "application/json"}

    def _request(self, method: str, url: str, **kw):
        r = self.session.request(method, url, headers=self._headers(), timeout=30, **kw)
        try:
            payload = r.json()
        except ValueError:
            payload = {"raw": r.text[:400]}
        if r.status_code >= 400 or (isinstance(payload, dict) and payload.get("status") == "error"):
            code = _error_code(payload)
            raise BrokerError(f"Upstox {method} {url} HTTP {r.status_code} {code}", code=code, payload=payload)
        return payload

    def place_order(self, *, instrument_token: str, transaction_type: str, order_type: str,
                    quantity: int, price: float = 0, trigger_price: float = 0,
                    product: str = "I", tag: str = "t2b1") -> dict:
        body = dict(
            quantity=int(quantity),
            product=product,
            validity="DAY",
            price=float(price or 0),
            tag=tag,
            instrument_token=instrument_token,
            order_type=order_type,
            transaction_type=transaction_type,
            disclosed_quantity=0,
            trigger_price=float(trigger_price or 0),
            is_amo=False,
            slice=False,
            market_protection=-1,
        )
        if self.dry_run:
            return {"status": "success", "data": {"order_ids": ["DRYRUN"]}, "dry_run": True, "body": body}
        return self._request("POST", f"{HFT}/v3/order/place", json=body)

    def modify_order(self, *, order_id: str, order_type: str, quantity: int,
                     price: float = 0, trigger_price: float = 0) -> dict:
        body = dict(
            quantity=int(quantity),
            validity="DAY",
            price=float(price or 0),
            order_id=order_id,
            order_type=order_type,
            disclosed_quantity=0,
            trigger_price=float(trigger_price or 0),
            market_protection=-1,
        )
        if self.dry_run:
            return {"status": "success", "data": {"order_id": order_id}, "dry_run": True, "body": body}
        return self._request("PUT", f"{HFT}/v3/order/modify", json=body)

    def cancel_order(self, order_id: str) -> dict:
        if self.dry_run:
            return {"status": "success", "data": {"order_id": order_id}, "dry_run": True}
        return self._request("DELETE", f"{HFT}/v3/order/cancel", params={"order_id": order_id})

    def orderbook(self) -> list[dict]:
        payload = self._request("GET", f"{V2}/v2/order/retrieve-all")
        data = payload.get("data") if isinstance(payload, dict) else payload
        return list(data or [])

    def positions(self) -> list[dict]:
        payload = self._request("GET", f"{V2}/v2/portfolio/short-term-positions")
        data = payload.get("data") if isinstance(payload, dict) else payload
        return list(data or [])

    def quotes(self, keys: list[str], token: str | None = None) -> dict:
        tok = token or self.token or os.environ.get("UPSTOX_ANALYTICS_TOKEN")
        if not tok:
            return {}
        q = ",".join(keys)
        r = self.session.get(
            f"{V2}/v2/market-quote/quotes",
            params={"instrument_key": q},
            headers={"Authorization": "Bearer " + tok, "Accept": "application/json"},
            timeout=20,
        )
        if r.status_code != 200:
            return {}
        data = (r.json() or {}).get("data") or {}
        out = {}
        for k, v in data.items():
            key = (v or {}).get("instrument_token") or k.replace(":", "|")
            out[key] = v
        return out

    def ltp(self, instrument_key: str) -> float | None:
        q = self.quotes([instrument_key])
        row = q.get(instrument_key) or next(iter(q.values()), None)
        if not row:
            return None
        px = row.get("last_price")
        return float(px) if px is not None else None

    def probe_mcx_orders(self, instrument_token: str) -> dict:
        """Dry-run availability check. quantity=0 cannot fill; UDAPI1161 means MCX API is off."""
        if not self.token:
            return dict(ok=False, mcx_orders_enabled=False, reason="no trading token")
        body = dict(
            quantity=0,
            product="I",
            validity="DAY",
            price=0,
            tag="t2b1-probe",
            instrument_token=instrument_token,
            order_type="MARKET",
            transaction_type="BUY",
            disclosed_quantity=0,
            trigger_price=0,
            is_amo=False,
            slice=False,
            market_protection=-1,
        )
        try:
            r = self.session.post(
                f"{HFT}/v3/order/place", json=body, headers=self._headers(), timeout=20,
            )
            try:
                payload = r.json()
            except ValueError:
                payload = {"raw": r.text[:300]}
            code = _error_code(payload)
            if code == MCX_DISABLED or "MCX" in str(payload) and "disabled" in str(payload).lower():
                return dict(ok=True, mcx_orders_enabled=False, reason="UDAPI1161 MCX API orders disabled",
                            error_code=code or MCX_DISABLED)
            # Quantity-zero / validation errors mean the MCX instrument was accepted far enough
            # to apply order-field checks, so API routing is available.
            if r.status_code in (400, 422) or (isinstance(payload, dict) and payload.get("status") == "error"):
                return dict(ok=True, mcx_orders_enabled=True, reason="probe rejected without UDAPI1161",
                            error_code=code, http=r.status_code)
            # A success on quantity 0 would be surprising; treat as enabled but do not keep any id.
            return dict(ok=True, mcx_orders_enabled=True, reason="probe accepted", http=r.status_code)
        except requests.RequestException as e:
            return dict(ok=False, mcx_orders_enabled=False, reason=str(e))

    def enter_bracket(self, *, symbol: str, instrument_token: str, side: str, lots: int,
                      stop: float, target: float, ref_price: float, ltp: float,
                      last_bar_end_ts: float, now_ts: float, trades_today: int) -> dict:
        """Market entry + immediate SL-M + 2.5R LIMIT target. Guardrails first."""
        check_symbol(symbol)
        check_lots(lots)
        check_one_trade(trades_today)
        check_collar(ref_price, ltp)
        check_stale_candle(last_bar_end_ts, now_ts)
        if lots > MAX_LOTS:
            raise GuardError("max_lots")
        buy = side == "LONG"
        entry_side = "BUY" if buy else "SELL"
        exit_side = "SELL" if buy else "BUY"
        entry = self.place_order(
            instrument_token=instrument_token, transaction_type=entry_side,
            order_type="MARKET", quantity=lots, tag=f"t2b1-{symbol}-entry",
        )
        sl = self.place_order(
            instrument_token=instrument_token, transaction_type=exit_side,
            order_type="SL-M", quantity=lots, trigger_price=stop, price=0,
            tag=f"t2b1-{symbol}-sl",
        )
        tp = self.place_order(
            instrument_token=instrument_token, transaction_type=exit_side,
            order_type="LIMIT", quantity=lots, price=target,
            tag=f"t2b1-{symbol}-tp",
        )
        return dict(entry=entry, stop=sl, target=tp)

    def move_stop_to_be(self, order_id: str, entry: float, lots: int = 1) -> dict:
        return self.modify_order(
            order_id=order_id, order_type="SL-M", quantity=lots,
            price=0, trigger_price=entry,
        )

    def flatten_market(self, *, instrument_token: str, side: str, lots: int) -> dict:
        # Closing a long is SELL; closing a short is BUY.
        txn = "SELL" if side == "LONG" else "BUY"
        return self.place_order(
            instrument_token=instrument_token, transaction_type=txn,
            order_type="MARKET", quantity=lots, tag="t2b1-flatten",
        )

    def cancel_pending(self, orders: list[dict] | None = None) -> list[str]:
        cancelled = []
        book = orders if orders is not None else self.orderbook()
        open_status = {"open", "pending", "trigger pending", "after market order req received",
                       "modify pending", "open pending", "not cancelled"}
        for o in book:
            status = str(o.get("status") or "").lower()
            key = str(o.get("instrument_token") or o.get("instrument_key") or "")
            if "MCX" not in key and not str(o.get("trading_symbol") or "").startswith(("GOLDM", "SILVERM")):
                continue
            if status in open_status or status in ("", "validation pending"):
                oid = o.get("order_id")
                if oid:
                    try:
                        self.cancel_order(oid)
                        cancelled.append(oid)
                    except BrokerError:
                        pass
        return cancelled

    def reconcile(self) -> dict:
        book = []
        pos = []
        try:
            book = self.orderbook()
        except BrokerError as e:
            return dict(ok=False, error=str(e), code=e.code)
        try:
            pos = self.positions()
        except BrokerError as e:
            return dict(ok=False, error=str(e), code=e.code, orderbook=book)
        mcx_pos = [p for p in pos if str(p.get("instrument_token") or "").startswith("MCX_")]
        return dict(ok=True, orderbook=book, positions=mcx_pos)
