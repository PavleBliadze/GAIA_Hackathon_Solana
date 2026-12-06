from __future__ import annotations

import json
import time
from collections import Counter
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from apps.payments.flitt import FlittClient
from apps.payments.main import create_app
from apps.payments.service import Payments
from apps.payments.store import Store, now
from packages.contracts.svc import ServiceClient
from packages.security import Signer, flitt_signature, flitt_verify, generate_keypair, token_hash

WALL_HEADERS = {"X-VeriPay-Service": "wall", "X-VeriPay-Service-Token": "wall-token"}
GATEWAY_HEADERS = {"X-VeriPay-Service": "gateway", "X-VeriPay-Service-Token": "gateway-token"}


class FakeFlitt:
    def __init__(self):
        self.calls = []
        self.orders = {}
        self.timeout_dispatch = False
        self.timeout_status = False
        self.bad_signature = False
        self.decline = False
        self.reverse_mode = "approved"
        self.before_dispatch = None

    @property
    def counts(self):
        return Counter(path for path, params in self.calls)

    def signed(self, data):
        data = {**data, "response_signature_string": "not trusted and may contain secrets"}
        data["signature"] = "invalid" if self.bad_signature else flitt_signature("test", data)
        return httpx.Response(200, json={"response": data})

    def __call__(self, request):
        assert request.url.host == "pay.flitt.com"
        data = json.loads(request.content)["request"]
        assert flitt_verify("test", data)
        assert data["merchant_id"] == 1549901
        path = request.url.path.removeprefix("/api")
        self.calls.append((path, data))
        oid = data["order_id"]
        if path in {"/checkout/url", "/recurring"}:
            if self.before_dispatch:
                self.before_dispatch(data)
            order = {"order_id": oid, "merchant_id": 1549901, "amount": data["amount"],
                     "actual_amount": data["amount"], "currency": data["currency"],
                     "response_status": "success", "order_status": "created", "reversal_amount": 0,
                     "payment_id": "pid_" + oid, "masked_card": "444455XXXXXX6666"}
            self.orders[oid] = order
            if path == "/recurring":
                order["order_status"] = "declined" if self.decline else "approved"
                if self.timeout_dispatch:
                    raise httpx.ReadTimeout("simulated after charge", request=request)
                return self.signed(order)
            return self.signed({"response_status": "success", "checkout_url": "https://pay.flitt.com/checkout/" + oid,
                                "payment_id": order["payment_id"]})
        if path == "/status/order_id":
            if self.timeout_status:
                raise httpx.ReadTimeout("status unavailable", request=request)
            return self.signed(self.orders.get(oid, {"response_status": "failure", "response_description": "Order not found"}))
        if path == "/reverse/order_id":
            if self.before_dispatch:
                self.before_dispatch(data)
            if self.reverse_mode in {"approved", "timeout"}:
                self.orders[oid]["reversal_amount"] += data["amount"]
                if self.orders[oid]["reversal_amount"] == self.orders[oid]["amount"]:
                    self.orders[oid]["order_status"] = "reversed"
            if self.reverse_mode == "timeout":
                raise httpx.ReadTimeout("simulated after reversal", request=request)
            return self.signed({"response_status": "success", "reverse_status": self.reverse_mode})
        raise AssertionError(path)


class FakeWall(ServiceClient):
    def __init__(self, sec):
        super().__init__(sec, "wall")
        self.claim_ok = True
        self.fail_claim = False
        self.fail_events = False
        self.claims = []
        self.events = []
        self.at_claim = None
        self.transport = httpx.MockTransport(self.handle)

    def request(self, method, path, *, headers=None, **kwargs):
        with httpx.Client(transport=self.transport, base_url=self.base) as client:
            return client.request(method, path, headers=self.headers(headers), **kwargs)

    def handle(self, request):
        assert request.headers["X-VeriPay-Service"] == "payments"
        assert request.headers["X-VeriPay-Service-Token"] == "payments-token"
        data = json.loads(request.content)
        if request.url.path.endswith("/claim"):
            self.claims.append((request.url.path, data))
            if self.at_claim:
                self.at_claim()
            if self.fail_claim:
                raise httpx.ReadTimeout("wall down", request=request)
            return httpx.Response(200, json={"ok": self.claim_ok, "reason": None if self.claim_ok else "revoked"})
        assert request.url.path == "/internal/payment-events"
        self.events.append(data)
        return httpx.Response(503 if self.fail_events else 204)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("OJK_RECONCILER", "0")
    private, public = generate_keypair()
    signer = Signer(private, "wall-key")
    sec = SimpleNamespace(service="payments", service_token="payments-token",
                          allowed_callers={"wall": token_hash("wall-token"), "gateway": token_hash("gateway-token")})
    flitt = FakeFlitt()
    rail = FlittClient({"merchant_id": 1549901, "secret": "test", "mode": "sandbox"},
                       transport=httpx.MockTransport(flitt))
    wall = FakeWall(sec)
    service = Payments(Store(tmp_path / "payments.db"), rail, wall, {"wall-key": public})

    def grant(**changes):
        payload = {"type": "payment_grant", "aud": "payments", "operation_id": "op_" + uuid4().hex,
                   "mode": "hosted_checkout", "tenant_id": "t_nino", "payer_id": "giorgi", "checkout_id": "cs_1",
                   "revision_hash": "revision-hash", "merchant_id": "m_alvani", "flitt_merchant_id": 1549901,
                   "amount": 100, "currency": "GEL", "description": "VeriPay sandbox", "expires_at": int(time.time()) + 300,
                   "nonce": uuid4().hex}
        payload.update(changes)
        return signer.sign(payload)

    def refund(oid, **changes):
        payload = {"type": "refund_grant", "aud": "payments", "operation_id": oid, "refund_id": "rf_" + uuid4().hex,
                   "case_id": "rc_1", "amount": 50, "currency": "GEL", "expires_at": int(time.time()) + 300,
                   "nonce": uuid4().hex}
        payload.update(changes)
        return signer.sign(payload)

    def enroll():
        record = {"enrollment_id": "enr_seed", "payer_id": "giorgi", "status": "ACTIVE", "amount": 100,
                  "currency": "GEL", "rectoken": "rectoken_super_private", "card_mask": "444455XXXXXX6666",
                  "created_at": now(), "updated_at": now()}
        with service.store.db.tx() as c:
            Store.insert(c, "enrollment", "enr_seed", record)

    app = create_app(service=service, secrets=sec)
    with TestClient(app) as client:
        client.headers.update(WALL_HEADERS)
        yield SimpleNamespace(client=client, service=service, flitt=flitt, wall=wall, rail=rail, sec=sec, app=app,
                              signer=signer, grant=grant, refund=refund, enroll=enroll, tmp_path=tmp_path)
