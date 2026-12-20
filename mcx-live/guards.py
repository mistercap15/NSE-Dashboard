"""Hard live-trading caps for GOLDM / SILVERM. Reduce-only; never widen risk."""
from __future__ import annotations

import os

ALLOWED_SYMBOLS = frozenset({"GOLDM", "SILVERM"})
MAX_LOTS = 1
MAX_TRADES_PER_SYMBOL_PER_DAY = 1
PRICE_COLLAR = 0.015  # ±1.5%
STALE_CANDLE_SECONDS = 20 * 60


class GuardError(RuntimeError):
    pass


def live_enabled() -> bool:
    return str(os.environ.get("MCX_LIVE_ENABLED", "")).strip().lower() in ("1", "true", "yes", "on")


def check_symbol(symbol: str) -> None:
    if symbol not in ALLOWED_SYMBOLS:
        raise GuardError(f"symbol {symbol} is not allowed")


def check_lots(lots: int) -> None:
    if int(lots) != MAX_LOTS:
        raise GuardError(f"max_lots={MAX_LOTS}, got {lots}")


def check_one_trade(existing_trade_count: int) -> None:
    if existing_trade_count >= MAX_TRADES_PER_SYMBOL_PER_DAY:
        raise GuardError("max_trades_per_symbol_per_day reached")


def check_collar(ref_price: float, ltp: float, collar: float = PRICE_COLLAR) -> None:
    if ref_price is None or ltp is None or ref_price <= 0:
        raise GuardError("price collar: missing reference or LTP")
    move = abs(float(ltp) - float(ref_price)) / float(ref_price)
    if move > collar:
        raise GuardError(f"price collar: LTP {ltp} is {move:.2%} from {ref_price} (limit {collar:.2%})")


def check_stale_candle(last_bar_end_ts: float | None, now_ts: float, max_age: float = STALE_CANDLE_SECONDS) -> None:
    if last_bar_end_ts is None:
        raise GuardError("stale-candle guard: no completed 15m bar")
    age = now_ts - last_bar_end_ts
    if age > max_age:
        raise GuardError(f"stale-candle guard: last bar is {age:.0f}s old")


def refuse_live_reason(*, confirm_live: bool, token_ok: bool, live_flag: bool) -> str | None:
    if not confirm_live:
        return "LIVE requires confirm_live: true"
    if not token_ok:
        return "LIVE requires an active Upstox trading token"
    if not live_flag:
        return "LIVE requires MCX_LIVE_ENABLED=true"
    return None
