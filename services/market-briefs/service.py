"""Isolated BullDesk Market Briefs archive and targeted Expo push service.
Run only behind TLS reverse proxy; no trading service, credentials or state.
"""
import datetime as dt
import hmac
import json
import os
import re
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

KINDS = {"pre-market", "focus-sector", "mcx-morning", "post-market", "mcx-evening", "smart-money", "weekly", "monthly-expiry"}
COMMODITIES = {"Gold Mini", "Silver Mini", "Crude Mini", "Natgas Mini"}
MAX_BODY = 64_000
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}:[a-z-]+", value) is not None and value.split(":")[1] in KINDS


def valid_token(value):
    return isinstance(value, str) and re.fullmatch(r"(?:ExpoPushToken|ExponentPushToken)\[[A-Za-z0-9_-]{8,200}\]", value) is not None


def validate_report(value):
    if not isinstance(value, dict):
        raise ValueError("invalid report")
    kind, report_id = value.get("kind"), value.get("id")
    if not valid_id(report_id) or report_id.split(":")[1] != kind:
        raise ValueError("invalid kind/id")
    title, body = value.get("title"), value.get("body")
    if not isinstance(title, str) or not title.strip() or len(title) > 100 or not isinstance(body, str) or not body.strip().endswith("_Analysis, not advice._") or len(body) > 12000:
        raise ValueError("invalid title/body")
    stamps = {}
    for k in ("asOf", "scheduledFor"):
        stamp = value.get(k)
        if not isinstance(stamp, str) or not stamp.endswith("Z"):
            raise ValueError("invalid timestamp")
        stamps[k] = dt.datetime.fromisoformat(stamp[:-1] + "+00:00")
    if stamps["scheduledFor"].astimezone(IST).date().isoformat() != report_id.split(":")[0]:
        raise ValueError("invalid report date")
    sources = value.get("sources")
    if not isinstance(sources, list) or not 1 <= len(sources) <= 24:
        raise ValueError("invalid sources")
    normalized_sources = []
    for s in sources:
        if not isinstance(s, dict) or not isinstance(s.get("label"), str) or len(s["label"]) > 100 or not isinstance(s.get("url"), str) or len(s["url"]) > 500:
            raise ValueError("invalid source")
        url = urllib.parse.urlparse(s["url"])
        if url.scheme != "https" or not url.hostname:
            raise ValueError("invalid source URL")
        normalized_sources.append({"label": s["label"], "url": s["url"]})
    context = value.get("context", {})
    if context is None:
        context = {}
    if not isinstance(context, dict):
        raise ValueError("invalid context")
    def short_text(v):
        return isinstance(v, str) and 0 < len(v) <= 100
    if kind == "pre-market":
        if set(context) - {"focusSector", "avoidSector", "focusStocks"}:
            raise ValueError("unexpected focus context")
        if any(context.get(k) is not None and not short_text(context[k]) for k in ("focusSector", "avoidSector")):
            raise ValueError("invalid focus context")
        stocks = context.get("focusStocks", [])
        if not isinstance(stocks, list) or len(stocks) > 3 or not all(short_text(v) for v in stocks):
            raise ValueError("invalid focus stocks")
    elif kind == "mcx-morning":
        if set(context) - {"starredCalls"}:
            raise ValueError("unexpected MCX context")
        calls = context.get("starredCalls", [])
        if not isinstance(calls, list) or len(calls) > 2:
            raise ValueError("invalid starred calls")
        for c in calls:
            if not isinstance(c, dict) or set(c) != {"commodity", "setup"} or c.get("commodity") not in COMMODITIES or not isinstance(c.get("setup"), str) or not c["setup"].strip() or len(c["setup"]) > 1000:
                raise ValueError("invalid starred call")
    elif context:
        raise ValueError("unexpected context")
    return dict(id=report_id, kind=kind, title=title.strip(), body=body.strip(),
                asOf=value["asOf"], scheduledFor=value["scheduledFor"],
                sources=normalized_sources, context=context)


def utc_now():
    return dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def expo_send(token, report):
    payload = dict(to=token, title="Market Briefs · " + report["title"],
                   body="Your new briefing is ready. Tap to read.", sound="default",
                   channelId="market-briefs",
                   data={"screen": "/market-briefs", "reportId": report["id"]})
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    access = os.environ.get("EXPO_PUSH_ACCESS_TOKEN")
    if access:
        headers["Authorization"] = "Bearer " + access
    req = urllib.request.Request("https://exp.host/--/api/v2/push/send",
                                 data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urllib.request.build_opener(NoRedirect()).open(req, timeout=8) as response:
        ticket = json.loads(response.read(128_000)).get("data", {})
    if ticket.get("status") == "ok":
        return {"status": "accepted-by-expo", "ticketId": ticket.get("id")}
    return {"status": "rejected", "deviceGone": ticket.get("details", {}).get("error") == "DeviceNotRegistered"}


class Archive:
    def __init__(self, database, send=expo_send):
        self.database, self.send = str(database), send
        with closing(self.connect()) as conn, conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS reports (
                    id TEXT PRIMARY KEY, scheduled_ms INTEGER NOT NULL,
                    report TEXT NOT NULL, delivery TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS reports_schedule ON reports(scheduled_ms DESC, id DESC);
                CREATE TABLE IF NOT EXISTS enrolled_device (
                    slot INTEGER PRIMARY KEY CHECK(slot=1), token TEXT NOT NULL
                );
            """)

    def connect(self):
        conn = sqlite3.connect(self.database, timeout=8)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=8000")
        conn.execute("PRAGMA synchronous=FULL")
        return conn

    @staticmethod
    def row(row):
        if row is None:
            return None
        return {**json.loads(row["report"]), "delivery": json.loads(row["delivery"])}

    def get(self, report_id):
        if not valid_id(report_id):
            raise ValueError("invalid report id")
        with closing(self.connect()) as conn:
            return self.row(conn.execute("SELECT report,delivery FROM reports WHERE id=?", (report_id,)).fetchone())

    def list(self, limit=30):
        with closing(self.connect()) as conn:
            rows = conn.execute("SELECT report,delivery FROM reports ORDER BY scheduled_ms DESC,id DESC LIMIT ?",
                                (min(90, max(1, int(limit))),)).fetchall()
            return [self.row(r) for r in rows]

    def health(self):
        with closing(self.connect()) as conn:
            registered = conn.execute("SELECT 1 FROM enrolled_device WHERE slot=1").fetchone() is not None
        return {"ok": True, "deviceRegistered": registered}

    def device(self, token, action):
        if not valid_token(token) or action not in ("enable", "disable", "status"):
            raise ValueError("invalid device request")
        if action == "status":
            with closing(self.connect()) as conn:
                row = conn.execute("SELECT 1 FROM enrolled_device WHERE slot=1 AND token=?", (token,)).fetchone()
                return {"ok": True, "enrolled": row is not None}
        with closing(self.connect()) as conn, conn:
            if action == "enable":
                conn.execute("INSERT INTO enrolled_device(slot,token) VALUES(1,?) ON CONFLICT(slot) DO UPDATE SET token=excluded.token", (token,))
            else:
                conn.execute("DELETE FROM enrolled_device WHERE slot=1 AND token=?", (token,))
        return {"ok": True}

    def publish(self, payload):
        report = validate_report(payload)
        now = utc_now()
        scheduled_ms = int(dt.datetime.fromisoformat(report["scheduledFor"][:-1] + "+00:00").timestamp() * 1000)
        report["createdAt"] = now
        pending = {"status": "pending", "at": now}
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT delivery FROM reports WHERE id=?", (report["id"],)).fetchone()
            if row is not None:
                return {"ok": True, "id": report["id"], "duplicate": True, "delivery": json.loads(row["delivery"])}
            conn.execute("INSERT INTO reports(id,scheduled_ms,report,delivery) VALUES(?,?,?,?)",
                         (report["id"], scheduled_ms, json.dumps(report), json.dumps(pending)))
            device = conn.execute("SELECT token FROM enrolled_device WHERE slot=1").fetchone()
        # Durable claim before any possible network send. Ambiguous outcomes are
        # visible as pending/unknown; duplicate POST never retries or broadcasts.
        status = {"status": "no-device", "at": now}
        if device:
            token = device["token"]
            try:
                result = self.send(token, report)
                removed = bool(result.pop("deviceGone", False))
                status = {**result, "at": utc_now()}
                if removed:
                    self.device(token, "disable")
            except urllib.error.HTTPError:
                status = {"status": "rejected", "at": utc_now()}
            except Exception:
                status = {"status": "unknown", "at": utc_now()}
        with closing(self.connect()) as conn, conn:
            conn.execute("UPDATE reports SET delivery=? WHERE id=?", (json.dumps(status), report["id"]))
        return {"ok": True, "id": report["id"], "duplicate": False, "delivery": status}


def make_handler(archive, secret):
    if len(secret) < 32:
        raise ValueError("service secret must be at least 32 characters")
    expected = ("Bearer " + secret).encode()
    class Handler(BaseHTTPRequestHandler):
        server_version = "Briefs"
        sys_version = ""
        def setup(self):
            super().setup()
            self.connection.settimeout(15)
        def log_message(self, format, *args):
            # Never log bearer credentials, device token, report content or query.
            pass
        def respond(self, status, data):
            raw = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)
        def dispatch(self):
            header = self.headers.get("Authorization", "")
            if not hmac.compare_digest(header.encode(), expected):
                self.respond(401, {"error": "unauthorized"})
                return
            url = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(url.query)
            try:
                if self.command == "GET":
                    if url.path == "/health":
                        result = archive.health()
                    elif url.path == "/reports":
                        result = {"reports": archive.list(int(query.get("limit", ["30"])[0]))}
                    elif url.path == "/report":
                        result = {"report": archive.get(query.get("id", [""])[0])}
                    else:
                        self.respond(404, {"error": "not found"}); return
                elif self.command == "POST":
                    if url.path not in ("/publish", "/device"):
                        self.respond(404, {"error": "not found"}); return
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_BODY:
                        self.respond(413, {"error": "invalid request length"}); return
                    payload = json.loads(self.rfile.read(length))
                    if not isinstance(payload, dict):
                        raise ValueError("invalid request")
                    result = archive.publish(payload) if url.path == "/publish" else archive.device(payload.get("token"), payload.get("action"))
                else:
                    self.respond(405, {"error": "method not allowed"}); return
                self.respond(200, result)
            except (ValueError, TypeError, OverflowError):
                self.respond(400, {"error": "invalid request"})
            except Exception:
                self.respond(503, {"error": "brief service unavailable"})
        do_GET = dispatch
        do_POST = dispatch
    return Handler


def main():
    os.umask(0o077)
    database = Path(os.environ.get("MARKET_BRIEFS_DB", "/var/lib/bulldesk-briefs/reports.sqlite3"))
    archive = Archive(database)
    handler = make_handler(archive, os.environ.get("MARKET_BRIEFS_SERVICE_SECRET", ""))
    server = ThreadingHTTPServer(("127.0.0.1", int(os.environ.get("MARKET_BRIEFS_PORT", "8095"))), handler)
    server.daemon_threads = True
    server.serve_forever()


if __name__ == "__main__":
    main()
