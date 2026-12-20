from __future__ import annotations

from db import connect, init_db, list_trades, session, upsert_trade


def test_wal_mode(mcx_env):
    conn = connect()
    init_db(conn)
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    conn.close()
    assert str(mode).lower() == "wal"


def test_trade_upsert_is_idempotent(mcx_env):
    row = dict(
        session_date="2026-12-21", symbol="GOLDM", contract="2027-02-05", mode="PAPER",
        side="LONG", lots=1, entry_price=100001, exit_price=101000, stop_price=99650,
        target_price=101575, exit_reason="TP", gross_pnl=1000, costs=50, net_pnl=950,
        entered_at="t0", exited_at="t1", trade_json={"n": 1},
    )
    with session() as conn:
        upsert_trade(conn, row)
        upsert_trade(conn, {**row, "net_pnl": 951, "trade_json": {"n": 2}})
        trades = list_trades(conn, symbol="GOLDM", mode="PAPER")
    assert len(trades) == 1
    assert trades[0]["net_pnl"] == 951


def test_tables_exist(mcx_env):
    with session() as conn:
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for t in ("daily_plans", "orders", "trades", "audit_log", "kv_state"):
        assert t in names
