from __future__ import annotations

from upstox_broker import UpstoxBroker


class FakeResp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.text = str(payload)

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, resp):
        self.resp = resp
        self.headers = {}
        self.last = None

    def post(self, url, json=None, headers=None, timeout=None):
        self.last = dict(url=url, json=json)
        return self.resp


def test_probe_detects_udapi1161():
    sess = FakeSession(FakeResp(400, {"status": "error", "errors": [{"errorCode": "UDAPI1161", "message": "MCX disabled"}]}))
    b = UpstoxBroker(token="tok", session=sess)
    out = b.probe_mcx_orders("MCX_FO|578779")
    assert out["mcx_orders_enabled"] is False
    assert sess.last["json"]["quantity"] == 0


def test_probe_quantity_error_means_mcx_routed():
    sess = FakeSession(FakeResp(400, {"status": "error", "errors": [{"errorCode": "UDAPI1052", "message": "quantity cannot be zero"}]}))
    b = UpstoxBroker(token="tok", session=sess)
    out = b.probe_mcx_orders("MCX_FO|578779")
    assert out["mcx_orders_enabled"] is True
