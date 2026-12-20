from __future__ import annotations

from db import default_kv, kv_get, session, upsert_plan
from tokens import decrypt_token, load_token, store_token
from worker import kill_switch


def test_fernet_roundtrip(mcx_env):
    with session() as conn:
        default_kv(conn)
        store_token(conn, "super-secret-token")
        tok, meta = load_token(conn)
        blob = kv_get(conn, "upstox_trading_token")
    assert tok == "super-secret-token"
    assert blob != "super-secret-token"
    assert decrypt_token(blob) == "super-secret-token"
    assert meta.get("expires_at")


def test_kill_switch_sets_off_and_audits(mcx_env):
    with session() as conn:
        default_kv(conn)
        upsert_plan(conn, dict(
            session_date=__import__("feed").now_ist().date().isoformat(),
            symbol="GOLDM", contract="x", instrument_key="MCX_FO|1",
            bias="Long", status="open", trigger_price=1, stop_price=1, be_price=1,
            target_price=1, atr14=1, ltp=123.0,
            open_position={"side": "LONG", "entry": 120, "stop": 110, "target": 140},
            plan_json={},
        ))
        result = kill_switch(conn, broker=None, mode="PAPER", ltps={"GOLDM": 123.0})
        mode = kv_get(conn, "mode")
        armed = kv_get(conn, "armed")
        n = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='kill'").fetchone()[0]
        trades = conn.execute("SELECT exit_reason FROM trades").fetchall()
    assert result["mode"] == "OFF"
    assert mode == "OFF"
    assert armed == "0"
    assert n == 1
    assert trades and trades[0]["exit_reason"] == "KILL"
