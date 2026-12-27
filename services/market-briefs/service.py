"""Isolated BullDesk Market Briefs archive and targeted Expo push service.
Run only behind TLS reverse proxy; no trading service, credentials or state.
"""
import datetime as dt
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import hmac
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

KINDS = {"pre-market", "focus-sector", "mcx-morning", "post-market", "mcx-evening", "smart-money", "weekly", "monthly-expiry"}
COMMODITIES = {"Gold Mini", "Silver Mini", "Crude Mini", "Natgas Mini"}
MAX_BODY = 64_000
MAX_DEVICES = 32
PAIR_TTL = 600
PAIR_LIMIT = 8


def valid_pair_id(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{43}", value) is not None


def valid_digest(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None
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
    def __init__(self, database, send=expo_send, clock=time.time):
        self.database, self.send, self.clock = str(database), send, clock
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
                CREATE TABLE IF NOT EXISTS brief_devices (
                    token TEXT PRIMARY KEY, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS brief_delivery (
                    report_id TEXT NOT NULL, device_hash TEXT NOT NULL, delivery TEXT NOT NULL,
                    PRIMARY KEY(report_id,device_hash)
                );
                CREATE TABLE IF NOT EXISTS brief_meta (key TEXT PRIMARY KEY,value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS publisher_pairs (
                    id TEXT PRIMARY KEY, proof_hash TEXT NOT NULL, epoch TEXT NOT NULL,
                    expires_at INTEGER NOT NULL, approved INTEGER NOT NULL DEFAULT 0 CHECK(approved IN (0,1))
                );
                CREATE INDEX IF NOT EXISTS publisher_pairs_expiry ON publisher_pairs(expires_at);
            """)
            conn.execute("BEGIN IMMEDIATE")
            if not conn.execute("SELECT 1 FROM brief_meta WHERE key='multi_device_v1'").fetchone():
                conn.execute("INSERT OR IGNORE INTO brief_devices(token,updated_at) SELECT token,? FROM enrolled_device", (utc_now(),))
                conn.execute("INSERT INTO brief_meta(key,value) VALUES('multi_device_v1','1')")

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
            count = conn.execute("SELECT COUNT(*) FROM brief_devices").fetchone()[0]
        return {"ok": True, "deviceRegistered": count > 0, "deviceCount": count}

    def device(self, token, action):
        if not valid_token(token) or action not in ("enable", "disable", "status"):
            raise ValueError("invalid device request")
        if action == "status":
            with closing(self.connect()) as conn:
                row = conn.execute("SELECT 1 FROM brief_devices WHERE token=?", (token,)).fetchone()
                return {"ok": True, "enrolled": row is not None}
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if action == "enable":
                existing = conn.execute("SELECT 1 FROM brief_devices WHERE token=?", (token,)).fetchone()
                if not existing and conn.execute("SELECT COUNT(*) FROM brief_devices").fetchone()[0] >= MAX_DEVICES:
                    raise ValueError("device limit")
                conn.execute("INSERT INTO brief_devices(token,updated_at) VALUES(?,?) ON CONFLICT(token) DO UPDATE SET updated_at=excluded.updated_at", (token, utc_now()))
            else:
                conn.execute("DELETE FROM brief_devices WHERE token=?", (token,))
                # Do not resurrect an opted-out legacy phone if old code is
                # temporarily restored. The migration marker prevents reimport.
                conn.execute("DELETE FROM enrolled_device WHERE token=?", (token,))
        return {"ok": True}

    @staticmethod
    def device_hash(token):
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def summarize(conn, report_id, at):
        rows = conn.execute("SELECT delivery FROM brief_delivery WHERE report_id=?", (report_id,)).fetchall()
        if not rows:
            return {"status": "no-device", "at": at, "targeted": 0, "accepted": 0,
                    "rejected": 0, "unknown": 0, "pending": 0, "skipped": 0}
        counts = {"accepted-by-expo": 0, "rejected": 0, "unknown": 0, "pending": 0, "skipped": 0}
        latest = at
        for row in rows:
            result = json.loads(row["delivery"])
            state = result.get("status")
            counts[state if state in counts else "unknown"] += 1
            latest = max(latest, result.get("at", at))
        accepted, targeted = counts["accepted-by-expo"], len(rows)
        if counts["pending"]:
            state = "pending"
        elif accepted == targeted:
            state = "accepted-by-expo"
        elif accepted:
            state = "partial"
        elif counts["unknown"]:
            state = "unknown"
        elif counts["rejected"]:
            state = "rejected"
        else:
            state = "no-device"
        return {"status": state, "at": latest, "targeted": targeted, "accepted": accepted,
                "rejected": counts["rejected"], "unknown": counts["unknown"],
                "pending": counts["pending"], "skipped": counts["skipped"]}

    def deliver(self, token, report):
        try:
            with closing(self.connect()) as conn:
                if conn.execute("SELECT 1 FROM brief_devices WHERE token=?", (token,)).fetchone() is None:
                    return {"status": "skipped", "at": utc_now()}
            result = self.send(token, report)
            if result.get("deviceGone"):
                self.device(token, "disable")
            # Only a delivery status is retained; no Expo token or ticket is exposed.
            state = result.get("status")
            if state not in ("accepted-by-expo", "rejected"):
                state = "unknown"
            return {"status": state, "at": utc_now()}
        except urllib.error.HTTPError:
            return {"status": "rejected", "at": utc_now()}
        except Exception:
            return {"status": "unknown", "at": utc_now()}

    def pair_start(self, pair_id, proof_hash, epoch):
        if not valid_pair_id(pair_id) or not valid_digest(proof_hash) or not valid_digest(epoch):
            raise ValueError("invalid pair")
        now = int(self.clock())
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM publisher_pairs WHERE expires_at<=? OR epoch!=?", (now, epoch))
            if conn.execute("SELECT COUNT(*) FROM publisher_pairs").fetchone()[0] >= PAIR_LIMIT:
                return {"ok": False, "reason": "limit"}
            try:
                conn.execute("INSERT INTO publisher_pairs(id,proof_hash,epoch,expires_at) VALUES(?,?,?,?)",
                             (pair_id, proof_hash, epoch, now + PAIR_TTL))
            except sqlite3.IntegrityError:
                return {"ok": False, "reason": "collision"}
        return {"ok": True, "expiresIn": PAIR_TTL}

    def pair_approve(self, pair_id, epoch):
        if not valid_pair_id(pair_id) or not valid_digest(epoch):
            raise ValueError("invalid pair")
        now = int(self.clock())
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT approved FROM publisher_pairs WHERE id=? AND epoch=? AND expires_at>?",
                               (pair_id, epoch, now)).fetchone()
            if row is None:
                return {"ok": False, "approved": False}
            if not row["approved"]:
                conn.execute("UPDATE publisher_pairs SET approved=1 WHERE id=?", (pair_id,))
        return {"ok": True, "approved": True}

    def pair_claim(self, pair_id, proof_hash, epoch):
        if not valid_pair_id(pair_id) or not valid_digest(proof_hash) or not valid_digest(epoch):
            raise ValueError("invalid pair")
        now = int(self.clock())
        with closing(self.connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT proof_hash,approved FROM publisher_pairs WHERE id=? AND epoch=? AND expires_at>?",
                               (pair_id, epoch, now)).fetchone()
            if row is None or not hmac.compare_digest(row["proof_hash"], proof_hash):
                return {"status": "invalid"}
            if not row["approved"]:
                return {"status": "pending"}
            conn.execute("DELETE FROM publisher_pairs WHERE id=?", (pair_id,))
        return {"status": "claimed"}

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
            tokens = [row["token"] for row in conn.execute("SELECT token FROM brief_devices ORDER BY token")]
            conn.executemany("INSERT INTO brief_delivery(report_id,device_hash,delivery) VALUES(?,?,?)",
                             [(report["id"], self.device_hash(token), json.dumps(pending)) for token in tokens])
            status = self.summarize(conn, report["id"], now)
            conn.execute("UPDATE reports SET delivery=? WHERE id=?", (json.dumps(status), report["id"]))
        # The durable per-report/per-device claim is committed before network
        # activity. A duplicate POST never retries any pending or unknown send.
        # Each target's failure is isolated and no credential is returned.
        if tokens:
            with ThreadPoolExecutor(max_workers=min(8, len(tokens))) as pool:
                futures = {pool.submit(self.deliver, token, report): self.device_hash(token) for token in tokens}
                for future in as_completed(futures):
                    device_hash = futures[future]
                    result = future.result()
                    with closing(self.connect()) as conn, conn:
                        conn.execute("BEGIN IMMEDIATE")
                        conn.execute("UPDATE brief_delivery SET delivery=? WHERE report_id=? AND device_hash=?",
                                     (json.dumps(result), report["id"], device_hash))
                        status = self.summarize(conn, report["id"], now)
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
                    if url.path not in ("/publish", "/device", "/pair/start", "/pair/approve", "/pair/claim"):
                        self.respond(404, {"error": "not found"}); return
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= MAX_BODY:
                        self.respond(413, {"error": "invalid request length"}); return
                    payload = json.loads(self.rfile.read(length))
                    if not isinstance(payload, dict):
                        raise ValueError("invalid request")
                    if url.path == "/publish":
                        result = archive.publish(payload)
                    elif url.path == "/device":
                        result = archive.device(payload.get("token"), payload.get("action"))
                    elif url.path == "/pair/start":
                        result = archive.pair_start(payload.get("pairId"), payload.get("proofHash"), payload.get("epoch"))
                    elif url.path == "/pair/approve":
                        result = archive.pair_approve(payload.get("pairId"), payload.get("epoch"))
                    else:
                        result = archive.pair_claim(payload.get("pairId"), payload.get("proofHash"), payload.get("epoch"))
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
