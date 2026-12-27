"""Standard-library tests: temporary local SQLite, loopback HTTP, mocked push, no production network."""
import concurrent.futures
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from http.server import ThreadingHTTPServer
from service import Archive, make_handler, validate_report

TOKEN="ExpoPushToken[abcdefghijk]"
OTHER="ExpoPushToken[otherabcdef]"
SECRET="a"*64

def report(kind="pre-market", context=None):
    return dict(id=f"2026-12-28:{kind}",kind=kind,title="Brief",body="No clean setup.\n_Analysis, not advice._",
                asOf="2026-12-28T03:00:00Z",scheduledFor="2026-12-28T03:00:00Z",
                sources=[{"label":"NSE","url":"https://nseindia.com"}],context=context or {})

class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"test.sqlite3"
        self.sent=[]
        self.archive=Archive(self.path, self.sender)
    def sender(self, token, body):
        self.sent.append((token,body["id"]))
        return {"status":"accepted-by-expo","ticketId":"mock-ticket"}
    def test_persisted_and_duplicate(self):
        self.archive.device(TOKEN,"enable")
        first=self.archive.publish(report(context={"focusSector":"IT","focusStocks":["DEMO"]}))
        self.assertEqual(first["delivery"]["status"],"accepted-by-expo")
        reopened=Archive(self.path, self.sender)
        self.assertTrue(reopened.health()["deviceRegistered"])
        self.assertTrue(reopened.publish(report())["duplicate"])
        self.assertEqual(len(self.sent),1)
        self.assertEqual(reopened.get("2026-12-28:pre-market")["context"]["focusSector"],"IT")
        self.assertEqual(len(reopened.list()),1)
    def test_atomic_duplicate_claim(self):
        self.archive.device(TOKEN,"enable")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            outcomes=list(pool.map(lambda _:self.archive.publish(report()),range(8)))
        self.assertEqual(sum(not x["duplicate"] for x in outcomes),1)
        self.assertEqual(len(self.sent),1)
    def test_device_scope_and_no_device(self):
        self.assertEqual(self.archive.publish(report())["delivery"]["status"],"no-device")
        self.archive.device(TOKEN,"enable")
        self.archive.device(OTHER,"enable")
        self.archive.device(TOKEN,"disable")
        self.archive.publish(report("focus-sector"))
        self.assertEqual(self.sent,[(OTHER,"2026-12-28:focus-sector")])
        self.archive.device(OTHER,"disable")
        self.assertFalse(self.archive.health()["deviceRegistered"])
    def test_status_checks_exact_token_without_changing_enrollment(self):
        self.assertEqual(self.archive.device(TOKEN,"status"),{"ok":True,"enrolled":False})
        self.archive.device(TOKEN,"enable")
        self.assertEqual(self.archive.device(TOKEN,"status"),{"ok":True,"enrolled":True})
        self.assertEqual(self.archive.device(OTHER,"status"),{"ok":True,"enrolled":False})
        self.assertTrue(self.archive.health()["deviceRegistered"])
        self.archive.device(OTHER,"disable")
        self.assertTrue(self.archive.device(TOKEN,"status")["enrolled"])
        self.archive.device(TOKEN,"disable")
        self.assertFalse(self.archive.device(TOKEN,"status")["enrolled"])
        with self.assertRaises(ValueError):
            self.archive.device("not-a-token","status")
    def test_ambiguous_send_never_retried(self):
        def fail(token, body):
            self.sent.append(token)
            raise TimeoutError()
        self.archive.send=fail
        self.archive.device(TOKEN,"enable")
        self.assertEqual(self.archive.publish(report())["delivery"]["status"],"unknown")
        self.assertTrue(self.archive.publish(report())["duplicate"])
        self.assertEqual(self.sent,[TOKEN])
    def test_restrict_context(self):
        for payload in (report(context={"journal":[]}),report("smart-money",{"focusSector":"IT"}),report("mcx-morning",{"starredCalls":[{"commodity":"Gold Mini","setup":"Wait","pnl":3}]})):
            with self.assertRaises(ValueError):
                validate_report(payload)
        self.assertEqual(validate_report(report("mcx-morning",{"starredCalls":[{"commodity":"Gold Mini","setup":"Wait"}]}))["context"]["starredCalls"][0]["commodity"],"Gold Mini")
    def test_device_gone_does_not_remove_new_device(self):
        def gone(token, body):
            self.archive.device(OTHER,"enable")
            return {"status":"rejected","deviceGone":True}
        self.archive.send=gone
        self.archive.device(TOKEN,"enable")
        self.archive.publish(report())
        self.assertTrue(self.archive.health()["deviceRegistered"])
        self.archive.send=self.sender
        self.archive.publish(report("focus-sector"))
        self.assertEqual(self.sent,[(OTHER,"2026-12-28:focus-sector")])
    def test_service_bearer_and_read_write(self):
        with self.assertRaises(ValueError):
            make_handler(self.archive,"short")
        server=ThreadingHTTPServer(("127.0.0.1",0),make_handler(self.archive,SECRET))
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        endpoint=f"http://127.0.0.1:{server.server_port}"
        def req(path,body=None,secret=None):
            headers={"Content-Type":"application/json"}
            if secret:headers["Authorization"]="Bearer "+secret
            request=urllib.request.Request(endpoint+path,data=None if body is None else json.dumps(body).encode(),headers=headers)
            with urllib.request.urlopen(request,timeout=5) as response:
                return json.load(response)
        for path,body in (("/health",None),("/reports",None),("/publish",report()),("/device",{"token":TOKEN,"action":"enable"})):
            with self.assertRaises(urllib.error.HTTPError) as error:
                req(path,body,"wrong")
            self.assertEqual(error.exception.code,401)
        self.assertTrue(req("/health",secret=SECRET)["ok"])
        self.assertTrue(req("/device",{"token":TOKEN,"action":"enable"},SECRET)["ok"])
        self.assertEqual(req("/device",{"token":TOKEN,"action":"status"},SECRET),{"ok":True,"enrolled":True})
        self.assertEqual(req("/device",{"token":OTHER,"action":"status"},SECRET),{"ok":True,"enrolled":False})
        self.assertTrue(req("/publish",report(),SECRET)["ok"])
        self.assertEqual(req("/report?id=2026-12-28%3Apre-market",secret=SECRET)["report"]["id"],"2026-12-28:pre-market")
        self.assertEqual(len(req("/reports?limit=90",secret=SECRET)["reports"]),1)

if __name__=="__main__":
    unittest.main()
