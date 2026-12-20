from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(mcx_env, monkeypatch):
    # Avoid network / feed during API tests.
    import api as api_mod
    import worker as worker_mod

    def fake_tick(*_a, **_k):
        from db import default_kv, kv_set, session, upsert_plan
        with session() as conn:
            default_kv(conn)
            kv_set(conn, "session_date", "2026-12-21")
            kv_set(conn, "last_tick_at", "2026-12-21T09:15:08+05:30")
            for sym, trig, stop in (("GOLDM", 100000.0, 99650.0), ("SILVERM", 90000.0, 89650.0)):
                upsert_plan(conn, dict(
                    session_date="2026-12-21", symbol=sym, contract="2027-02-05",
                    instrument_key="MCX_FO|1", bias="Long", status="watching",
                    trigger_price=trig, stop_price=stop, be_price=trig + 1.5 * (trig - stop),
                    target_price=trig + 2.5 * (trig - stop), atr14=1000.0, ltp=trig - 10,
                    open_position=None, plan_json={"ok": True},
                ))
        return dict(mode="PAPER")

    monkeypatch.setattr(api_mod, "run_tick", fake_tick)
    monkeypatch.setattr(worker_mod, "run_tick", fake_tick)
    # status() imports run_tick from worker at module level in api.py
    from api import app
    with TestClient(app) as c:
        yield c


def _auth():
    return {"Authorization": "Bearer test-secret-value-32chars-minimum"}


def test_health_open(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_status_requires_bearer(client):
    assert client.get("/api/mcx/status").status_code == 401
    r = client.get("/api/mcx/status", headers=_auth())
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "PAPER"
    assert "ideas" in body
    symbols = {i["symbol"] for i in body["ideas"]}
    assert symbols == {"GOLDM", "SILVERM"}
    gold = next(i for i in body["ideas"] if i["symbol"] == "GOLDM")
    assert gold["trigger_price"] == 100000.0
    assert gold["status"] == "watching"
    assert set(body["summary"]) >= {"total_trades", "wins", "losses", "win_rate", "net_pnl", "today_pnl"}
    assert "upstox_token" in body
    assert body["live_ready"] is False


def test_mode_live_refused_without_confirm(client):
    r = client.post("/api/mcx/mode", headers=_auth(), json={"mode": "LIVE"})
    assert r.status_code == 403


def test_mode_live_refused_without_flag_and_token(client, monkeypatch):
    r = client.post("/api/mcx/mode", headers=_auth(), json={"mode": "LIVE", "confirm_live": True})
    assert r.status_code == 403
    monkeypatch.setenv("MCX_LIVE_ENABLED", "true")
    r = client.post("/api/mcx/mode", headers=_auth(), json={"mode": "LIVE", "confirm_live": True})
    assert r.status_code == 403  # still no token


def test_mode_paper_and_off(client):
    r = client.post("/api/mcx/mode", headers=_auth(), json={"mode": "OFF"})
    assert r.status_code == 200
    assert r.json()["mode"] == "OFF"
    r = client.post("/api/mcx/mode", headers=_auth(), json={"mode": "PAPER"})
    assert r.json()["mode"] == "PAPER"


def test_arm_does_not_change_mode(client):
    r = client.post("/api/mcx/arm", headers=_auth(), json={"armed": False})
    assert r.status_code == 200
    assert r.json()["armed"] is False
    st = client.get("/api/mcx/status", headers=_auth()).json()
    assert st["armed"] is False
    assert st["mode"] == "PAPER"


def test_kill_requires_confirm_and_flattens(client):
    assert client.post("/api/mcx/kill", headers=_auth(), json={"confirm": False}).status_code == 400
    # seed an open paper position
    from db import session, upsert_plan
    with session() as conn:
        upsert_plan(conn, dict(
            session_date="2026-12-21", symbol="GOLDM", contract="2027-02-05",
            instrument_key="MCX_FO|1", bias="Long", status="open",
            trigger_price=100000, stop_price=99650, be_price=100825, target_price=101375,
            atr14=1000, ltp=100400,
            open_position={"side": "LONG", "entry": 100200, "stop": 99650, "target": 101575},
            plan_json={},
        ))
    r = client.post("/api/mcx/kill", headers=_auth(), json={"confirm": True})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "OFF"
    assert body["armed"] is False
    st = client.get("/api/mcx/status", headers=_auth()).json()
    assert st["mode"] == "OFF"
    assert st["armed"] is False
    from db import connect, init_db
    conn = connect()
    init_db(conn)
    n = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='kill'").fetchone()[0]
    conn.close()
    assert n >= 1


def test_trades_filter(client):
    from db import session, upsert_trade
    with session() as conn:
        upsert_trade(conn, dict(
            session_date="2026-12-21", symbol="GOLDM", contract="x", mode="PAPER",
            side="LONG", lots=1, entry_price=1, exit_price=2, stop_price=0, target_price=3,
            exit_reason="TP", gross_pnl=10, costs=1, net_pnl=9,
            entered_at="a", exited_at="b",
        ))
        upsert_trade(conn, dict(
            session_date="2026-12-21", symbol="SILVERM", contract="y", mode="LIVE",
            side="SHORT", lots=1, entry_price=1, exit_price=2, stop_price=0, target_price=3,
            exit_reason="SL", gross_pnl=-10, costs=1, net_pnl=-11,
            entered_at="a", exited_at="b",
        ))
    r = client.get("/api/mcx/trades?symbol=GOLDM&mode=PAPER", headers=_auth())
    assert r.status_code == 200
    trades = r.json()["trades"]
    assert len(trades) == 1
    assert trades[0]["symbol"] == "GOLDM"
    r = client.get("/api/mcx/trades?symbol=ALL&mode=LIVE", headers=_auth())
    assert len(r.json()["trades"]) == 1
    assert r.json()["trades"][0]["mode"] == "LIVE"


def test_live_mode_succeeds_when_all_gates_pass(client, monkeypatch):
    monkeypatch.setenv("MCX_LIVE_ENABLED", "true")
    from db import session
    from tokens import store_token
    with session() as conn:
        store_token(conn, "trading-token-value")
    r = client.post("/api/mcx/mode", headers=_auth(), json={"mode": "LIVE", "confirm_live": True})
    assert r.status_code == 200
    assert r.json()["mode"] == "LIVE"
