"""SQLite WAL store for the MCX T2-B1 droplet service.

API and worker share one file. WAL + busy timeout + an exclusive flock keep
the two processes from contending on writes.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_plans (
    session_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    contract TEXT,
    instrument_key TEXT,
    bias TEXT,
    status TEXT,
    trigger_price REAL,
    stop_price REAL,
    be_price REAL,
    target_price REAL,
    atr14 REAL,
    ltp REAL,
    open_position TEXT,
    plan_json TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_date, symbol)
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    mode TEXT NOT NULL,
    role TEXT NOT NULL,
    broker_order_id TEXT,
    side TEXT,
    lots INTEGER,
    order_type TEXT,
    price REAL,
    trigger_price REAL,
    status TEXT,
    payload TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    contract TEXT,
    mode TEXT NOT NULL,
    side TEXT,
    lots INTEGER NOT NULL DEFAULT 1,
    entry_price REAL,
    exit_price REAL,
    stop_price REAL,
    target_price REAL,
    exit_reason TEXT,
    gross_pnl REAL,
    costs REAL,
    net_pnl REAL,
    entered_at TEXT,
    exited_at TEXT,
    trade_json TEXT,
    UNIQUE (session_date, symbol, mode)
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS kv_state (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_trades_mode_symbol ON trades (mode, symbol, session_date);
CREATE INDEX IF NOT EXISTS idx_orders_session ON orders (session_date, symbol, mode);
"""


def now_ist() -> dt.datetime:
    return dt.datetime.now(IST)


def iso_now() -> str:
    return now_ist().isoformat()


def data_dir() -> Path:
    p = Path(os.environ.get("MCX_DATA_DIR") or (Path(__file__).resolve().parent / "data"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def db_path() -> Path:
    return Path(os.environ.get("MCX_DB_PATH") or (data_dir() / "mcx.db"))


def lock_path() -> Path:
    return Path(os.environ.get("MCX_LOCK_PATH") or (data_dir() / "mcx.lock"))


_local = threading.local()


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = Path(path or db_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db(conn: sqlite3.Connection | None = None) -> sqlite3.Connection:
    own = conn is None
    conn = conn or connect()
    conn.executescript(SCHEMA)
    if own:
        return conn
    return conn


@contextmanager
def file_lock(exclusive: bool = True):
    """Process-level lock so API mutations and the timer worker serialize."""
    path = lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "a+")
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        yield fh
    finally:
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        fh.close()


@contextmanager
def session(exclusive: bool = True):
    with file_lock(exclusive=exclusive):
        conn = connect()
        try:
            init_db(conn)
            conn.execute("BEGIN IMMEDIATE" if exclusive else "BEGIN")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()


def kv_get(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM kv_state WHERE key=?", (key,)).fetchone()
    if row is None:
        return default
    return row["value"]


def kv_set(conn: sqlite3.Connection, key: str, value) -> None:
    if value is None:
        conn.execute("DELETE FROM kv_state WHERE key=?", (key,))
        return
    if not isinstance(value, str):
        value = json.dumps(value)
    conn.execute(
        "INSERT INTO kv_state(key, value, updated_at) VALUES(?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, iso_now()),
    )


def audit(conn: sqlite3.Connection, action: str, detail=None) -> None:
    if detail is not None and not isinstance(detail, str):
        detail = json.dumps(detail, default=str)
    conn.execute(
        "INSERT INTO audit_log(ts, action, detail) VALUES(?,?,?)",
        (iso_now(), action, detail),
    )


def upsert_plan(conn: sqlite3.Connection, row: dict) -> None:
    conn.execute(
        """
        INSERT INTO daily_plans(
            session_date, symbol, contract, instrument_key, bias, status,
            trigger_price, stop_price, be_price, target_price, atr14, ltp,
            open_position, plan_json, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(session_date, symbol) DO UPDATE SET
            contract=excluded.contract,
            instrument_key=excluded.instrument_key,
            bias=excluded.bias,
            status=excluded.status,
            trigger_price=excluded.trigger_price,
            stop_price=excluded.stop_price,
            be_price=excluded.be_price,
            target_price=excluded.target_price,
            atr14=excluded.atr14,
            ltp=excluded.ltp,
            open_position=excluded.open_position,
            plan_json=excluded.plan_json,
            updated_at=excluded.updated_at
        """,
        (
            row["session_date"], row["symbol"], row.get("contract"), row.get("instrument_key"),
            row.get("bias"), row.get("status"), row.get("trigger_price"), row.get("stop_price"),
            row.get("be_price"), row.get("target_price"), row.get("atr14"), row.get("ltp"),
            json.dumps(row["open_position"]) if isinstance(row.get("open_position"), (dict, list))
            else row.get("open_position"),
            json.dumps(row["plan_json"]) if isinstance(row.get("plan_json"), (dict, list))
            else row.get("plan_json"),
            iso_now(),
        ),
    )


def upsert_trade(conn: sqlite3.Connection, row: dict) -> None:
    """Idempotent on (session_date, symbol, mode)."""
    conn.execute(
        """
        INSERT INTO trades(
            session_date, symbol, contract, mode, side, lots, entry_price, exit_price,
            stop_price, target_price, exit_reason, gross_pnl, costs, net_pnl,
            entered_at, exited_at, trade_json
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(session_date, symbol, mode) DO UPDATE SET
            contract=excluded.contract,
            side=excluded.side,
            lots=excluded.lots,
            entry_price=excluded.entry_price,
            exit_price=excluded.exit_price,
            stop_price=excluded.stop_price,
            target_price=excluded.target_price,
            exit_reason=excluded.exit_reason,
            gross_pnl=excluded.gross_pnl,
            costs=excluded.costs,
            net_pnl=excluded.net_pnl,
            entered_at=excluded.entered_at,
            exited_at=excluded.exited_at,
            trade_json=excluded.trade_json
        """,
        (
            row["session_date"], row["symbol"], row.get("contract"), row["mode"],
            row.get("side"), int(row.get("lots") or 1), row.get("entry_price"),
            row.get("exit_price"), row.get("stop_price"), row.get("target_price"),
            row.get("exit_reason"), row.get("gross_pnl"), row.get("costs"),
            row.get("net_pnl"), row.get("entered_at"), row.get("exited_at"),
            json.dumps(row["trade_json"]) if isinstance(row.get("trade_json"), (dict, list))
            else row.get("trade_json"),
        ),
    )


def insert_order(conn: sqlite3.Connection, row: dict) -> int:
    cur = conn.execute(
        """
        INSERT INTO orders(
            session_date, symbol, mode, role, broker_order_id, side, lots,
            order_type, price, trigger_price, status, payload, created_at, updated_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            row["session_date"], row["symbol"], row["mode"], row["role"],
            row.get("broker_order_id"), row.get("side"), row.get("lots"),
            row.get("order_type"), row.get("price"), row.get("trigger_price"),
            row.get("status"),
            json.dumps(row["payload"]) if isinstance(row.get("payload"), (dict, list))
            else row.get("payload"),
            iso_now(), iso_now(),
        ),
    )
    return int(cur.lastrowid)


def update_order(conn: sqlite3.Connection, order_id: int, **fields) -> None:
    if not fields:
        return
    fields["updated_at"] = iso_now()
    cols = ", ".join(f"{k}=?" for k in fields)
    conn.execute(f"UPDATE orders SET {cols} WHERE id=?", (*fields.values(), order_id))


def list_trades(conn: sqlite3.Connection, symbol: str = "ALL", mode: str | None = None) -> list[dict]:
    q = "SELECT * FROM trades WHERE 1=1"
    args: list = []
    if symbol and symbol != "ALL":
        q += " AND symbol=?"
        args.append(symbol)
    if mode:
        q += " AND mode=?"
        args.append(mode)
    q += " ORDER BY session_date DESC, symbol ASC, id DESC"
    return [dict(r) for r in conn.execute(q, args).fetchall()]


def plans_for(conn: sqlite3.Connection, session_date: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM daily_plans WHERE session_date=? ORDER BY symbol",
        (session_date,),
    ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        if d.get("open_position"):
            try:
                d["open_position"] = json.loads(d["open_position"])
            except json.JSONDecodeError:
                pass
        out.append(d)
    return out


def trade_summary(conn: sqlite3.Connection, mode: str, today: str) -> dict:
    rows = [dict(r) for r in conn.execute(
        "SELECT net_pnl, session_date FROM trades WHERE mode=? AND exit_price IS NOT NULL",
        (mode,),
    ).fetchall()]
    wins = sum(1 for r in rows if (r["net_pnl"] or 0) > 0)
    losses = sum(1 for r in rows if (r["net_pnl"] or 0) <= 0)
    total = len(rows)
    net = sum(float(r["net_pnl"] or 0) for r in rows)
    today_pnl = sum(float(r["net_pnl"] or 0) for r in rows if r["session_date"] == today)
    return dict(
        total_trades=total,
        wins=wins,
        losses=losses,
        win_rate=(wins / total) if total else 0.0,
        net_pnl=round(net, 2),
        today_pnl=round(today_pnl, 2),
    )


def default_kv(conn: sqlite3.Connection) -> None:
    if kv_get(conn, "mode") is None:
        kv_set(conn, "mode", os.environ.get("MCX_MODE") or "PAPER")
    if kv_get(conn, "armed") is None:
        kv_set(conn, "armed", "1")
    if kv_get(conn, "last_tick_at") is None:
        kv_set(conn, "last_tick_at", "")
