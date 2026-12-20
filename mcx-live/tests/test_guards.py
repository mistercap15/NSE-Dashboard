from __future__ import annotations

import pytest

from guards import (
    GuardError,
    check_collar,
    check_lots,
    check_one_trade,
    check_stale_candle,
    check_symbol,
    refuse_live_reason,
)
from upstox_broker import UpstoxBroker


def test_allowed_symbols():
    check_symbol("GOLDM")
    check_symbol("SILVERM")
    with pytest.raises(GuardError):
        check_symbol("CRUDEOIL")


def test_max_lots_is_one():
    check_lots(1)
    with pytest.raises(GuardError):
        check_lots(2)


def test_one_trade_per_symbol_per_day():
    check_one_trade(0)
    with pytest.raises(GuardError):
        check_one_trade(1)


def test_price_collar_1_5_pct():
    check_collar(100000, 101000)  # 1.0%
    with pytest.raises(GuardError):
        check_collar(100000, 102000)  # 2.0%


def test_stale_candle_guard():
    check_stale_candle(1000, 1000 + 60)
    with pytest.raises(GuardError):
        check_stale_candle(1000, 1000 + 21 * 60)
    with pytest.raises(GuardError):
        check_stale_candle(None, 1000)


def test_live_mode_refusals():
    assert refuse_live_reason(confirm_live=False, token_ok=True, live_flag=True)
    assert refuse_live_reason(confirm_live=True, token_ok=False, live_flag=True)
    assert refuse_live_reason(confirm_live=True, token_ok=True, live_flag=False)
    assert refuse_live_reason(confirm_live=True, token_ok=True, live_flag=True) is None


def test_enter_bracket_enforces_guards():
    b = UpstoxBroker(token="x", dry_run=True)
    with pytest.raises(GuardError):
        b.enter_bracket(
            symbol="CRUDEOIL", instrument_token="MCX_FO|1", side="LONG", lots=1,
            stop=1, target=2, ref_price=100, ltp=100, last_bar_end_ts=1, now_ts=2,
            trades_today=0,
        )
    out = b.enter_bracket(
        symbol="GOLDM", instrument_token="MCX_FO|1", side="LONG", lots=1,
        stop=99650, target=101575, ref_price=100000, ltp=100100,
        last_bar_end_ts=1000, now_ts=1010, trades_today=0,
    )
    assert out["entry"]["dry_run"] is True
    assert out["stop"]["body"]["order_type"] == "SL-M"
    assert out["target"]["body"]["order_type"] == "LIMIT"
