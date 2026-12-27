"""Standard-library tests: temporary local SQLite, loopback HTTP, mocked push, no production network."""
import concurrent.futures
import json
import sqlite3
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
        self.archive.device(OTHER,"enable")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            outcomes=list(pool.map(lambda _:self.archive.publish(report()),range(8)))
        self.assertEqual(sum(not x["duplicate"] for x in outcomes),1)
        self.assertCountEqual(self.sent,[(TOKEN,"2026-12-28:pre-market"),(OTHER,"2026-12-28:pre-market")])
    def test_device_scope_and_no_device(self):
        self.assertEqual(self.archive.publish(report())["delivery"]["status"],"no-device")
        self.archive.device(TOKEN,"enable")
        self.archive.device(OTHER,"enable")
        self.assertEqual(self.archive.health()["deviceCount"],2)
        self.assertTrue(self.archive.device(TOKEN,"status")["enrolled"])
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
    def test_legacy_enrollment_migrates_once_and_never_resurrects(self):
        legacy=Path(self.temp.name)/"legacy.sqlite3"
        with sqlite3.connect(legacy) as conn:
            conn.execute("CREATE TABLE enrolled_device(slot INTEGER PRIMARY KEY,token TEXT NOT NULL)")
            conn.execute("INSERT INTO enrolled_device VALUES(1,?)",(TOKEN,))
        migrated=Archive(legacy,self.sender)
        self.assertTrue(migrated.device(TOKEN,"status")["enrolled"])
        migrated.device(OTHER,"enable")
        self.assertEqual(migrated.health()["deviceCount"],2)
        migrated.device(TOKEN,"disable")
        reopened=Archive(legacy,self.sender)
        self.assertFalse(reopened.device(TOKEN,"status")["enrolled"])
        self.assertTrue(reopened.device(OTHER,"status")["enrolled"])

    def test_multi_phone_failure_isolation_and_no_token_disclosure(self):
        def sender(token,body):
            self.sent.append(token)
            if token==TOKEN:
                return {"status":"rejected","deviceGone":True}
            return {"status":"accepted-by-expo","ticketId":"sensitive-ticket"}
        self.archive.send=sender
        self.archive.device(TOKEN,"enable")
        self.archive.device(OTHER,"enable")
        result=self.archive.publish(report())
        self.assertEqual(result["delivery"]["status"],"partial")
        self.assertEqual(result["delivery"]["targeted"],2)
        self.assertEqual(result["delivery"]["accepted"],1)
        self.assertEqual(result["delivery"]["rejected"],1)
        self.assertCountEqual(self.sent,[TOKEN,OTHER])
        self.assertTrue(self.archive.publish(report())["duplicate"])
        self.assertEqual(len(self.sent),2)
        self.assertFalse(self.archive.device(TOKEN,"status")["enrolled"])
        self.assertTrue(self.archive.device(OTHER,"status")["enrolled"])
        serialized=json.dumps([result,self.archive.get(report()["id"]),self.archive.list(),self.archive.health()])
        self.assertNotIn(TOKEN,serialized)
        self.assertNotIn(OTHER,serialized)
        self.assertNotIn("sensitive-ticket",serialized)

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
    def test_pairing_bound_one_use_and_rotation(self):
        pair_id, proof_hash, epoch = "a"*43, "b"*64, "c"*64
        self.assertTrue(self.archive.pair_start(pair_id,proof_hash,epoch)["ok"])
        self.assertEqual(self.archive.pair_claim(pair_id,proof_hash,epoch)["status"],"pending")
        self.assertFalse(self.archive.pair_approve(pair_id,"d"*64)["approved"])
        self.assertTrue(self.archive.pair_approve(pair_id,epoch)["approved"])
        self.assertEqual(self.archive.pair_claim(pair_id,"e"*64,epoch)["status"],"invalid")
        self.assertEqual(self.archive.pair_claim(pair_id,proof_hash,"d"*64)["status"],"invalid")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            states=list(pool.map(lambda _:self.archive.pair_claim(pair_id,proof_hash,epoch)["status"],range(4)))
        self.assertEqual(states.count("claimed"),1)
        self.assertEqual(states.count("invalid"),3)
        self.assertFalse(self.archive.pair_approve(pair_id,epoch)["approved"])

    def test_pairing_expiry_cap_and_epoch_cleanup(self):
        clock=[1000]
        archive=Archive(self.path,self.sender,clock=lambda:clock[0])
        epoch="c"*64
        for n in range(8):
            self.assertTrue(archive.pair_start(str(n)*43,"b"*64,epoch)["ok"])
        self.assertFalse(archive.pair_start("z"*43,"b"*64,epoch)["ok"])
        clock[0]+=601
        self.assertFalse(archive.pair_approve("0"*43,epoch)["approved"])
        self.assertEqual(archive.pair_claim("0"*43,"b"*64,epoch)["status"],"invalid")
        self.assertTrue(archive.pair_start("z"*43,"b"*64,epoch)["ok"])
        self.assertTrue(archive.pair_start("y"*43,"b"*64,"d"*64)["ok"])
        self.assertFalse(archive.pair_approve("z"*43,epoch)["approved"])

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
        for path,body in (("/health",None),("/reports",None),("/publish",report()),("/device",{"token":TOKEN,"action":"enable"}),("/pair/start",{"pairId":"a"*43,"proofHash":"b"*64,"epoch":"c"*64}),("/pair/approve",{"pairId":"a"*43,"epoch":"c"*64}),("/pair/claim",{"pairId":"a"*43,"proofHash":"b"*64,"epoch":"c"*64})):
            with self.assertRaises(urllib.error.HTTPError) as error:
                req(path,body,"wrong")
            self.assertEqual(error.exception.code,401)
        self.assertTrue(req("/health",secret=SECRET)["ok"])
        pair={"pairId":"a"*43,"proofHash":"b"*64,"epoch":"c"*64}
        self.assertTrue(req("/pair/start",pair,SECRET)["ok"])
        self.assertTrue(req("/pair/approve",{"pairId":pair["pairId"],"epoch":pair["epoch"]},SECRET)["approved"])
        self.assertEqual(req("/pair/claim",pair,SECRET)["status"],"claimed")
        self.assertEqual(req("/pair/claim",pair,SECRET)["status"],"invalid")
        self.assertTrue(req("/device",{"token":TOKEN,"action":"enable"},SECRET)["ok"])
        self.assertEqual(req("/device",{"token":TOKEN,"action":"status"},SECRET),{"ok":True,"enrolled":True})
        self.assertEqual(req("/device",{"token":OTHER,"action":"status"},SECRET),{"ok":True,"enrolled":False})
        self.assertTrue(req("/publish",report(),SECRET)["ok"])
        self.assertEqual(req("/report?id=2026-12-28%3Apre-market",secret=SECRET)["report"]["id"],"2026-12-28:pre-market")
        self.assertEqual(len(req("/reports?limit=90",secret=SECRET)["reports"]),1)

if __name__=="__main__":
    unittest.main()
