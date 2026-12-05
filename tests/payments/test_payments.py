from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import httpx
import pytest
from fastapi.testclient import TestClient

from apps.payments.flitt import FlittClient, FlittError, SandboxRefused, redacted
from apps.payments.main import create_app
from apps.payments.service import Payments
from apps.payments.store import Store
from packages.contracts.db import loads
from packages.security import Signer, flitt_signature, generate_keypair

from .conftest import GATEWAY_HEADERS


def create(env, grant=None):
    response = env.client.post("/internal/operations", json={"grant": grant or env.grant()})
    assert response.status_code == 200, response.text
    return response.json()


def paid(env):
    env.enroll()
    record = create(env, env.grant(mode="saved_card"))
    assert record["status"] == "PAID"
    return record


def events(env, status):
    return [loads(r["body"]) for r in env.service.store.db.all("SELECT body FROM outbox")
            if loads(r["body"])["status"] == status]


@pytest.mark.parametrize("changes", [
    {"aud": "wall"}, {"expires_at": 1}, {"flitt_merchant_id": 999}, {"amount": True},
    {"amount": -1}, {"currency": "USD"}, {"type": "refund_grant"}, {"nonce": ""},
])
def test_invalid_grants_never_reach_flitt(env, changes):
    response = env.client.post("/internal/operations", json={"grant": env.grant(**changes)})
    assert response.status_code == 403
    assert set(response.json()["detail"]) == {"code", "message"}
    assert not env.flitt.calls and not env.wall.claims


def test_bad_signature_and_unpinned_key(env):
    grant = env.grant()
    grant["payload"]["amount"] = 999
    assert env.client.post("/internal/operations", json={"grant": grant}).status_code == 403
    private, _ = generate_keypair()
    rogue = Signer(private, "untrusted").sign(env.grant()["payload"])
    assert env.client.post("/internal/operations", json={"grant": rogue}).status_code == 403
    assert not env.flitt.calls


def test_nonce_replay_and_operation_conflict(env):
    original = env.grant()
    create(env, original)
    reused = env.grant(nonce=original["payload"]["nonce"])
    response = env.client.post("/internal/operations", json={"grant": reused})
    assert response.status_code == 403 and response.json()["detail"]["code"] == "nonce_reused"
    conflict = env.grant(operation_id=original["payload"]["operation_id"], amount=200)
    response = env.client.post("/internal/operations", json={"grant": conflict})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "operation_conflict"
    assert env.flitt.counts["/checkout/url"] == 1


def test_duplicate_grant_only_dispatches_once_and_survives_restart(env):
    grant = env.grant()
    with ThreadPoolExecutor(max_workers=4) as pool:
        records = list(pool.map(lambda _: env.service.create_operation(grant), range(4)))
    assert len({r["operation_id"] for r in records}) == 1
    restarted = Payments(Store(env.tmp_path / "payments.db"), env.rail, env.wall, env.service.keys)
    assert restarted.create_operation(grant)["status"] == "AWAITING_PAYER"
    assert env.flitt.counts["/checkout/url"] == 1 and len(env.wall.claims) == 1


def test_independent_workers_reserve_one_dispatch(env):
    grant = env.grant()
    other = Payments(Store(env.tmp_path / "payments.db"), env.rail, env.wall, env.service.keys)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda svc: svc.create_operation(grant), [env.service, other]))
    assert len({r["operation_id"] for r in results}) == 1
    assert env.flitt.counts["/checkout/url"] == 1 and len(env.wall.claims) == 1


def test_expired_exact_retry_is_read_only(env, monkeypatch):
    grant = env.grant()
    create(env, grant)
    monkeypatch.setattr("apps.payments.service.time.time", lambda: grant["payload"]["expires_at"] + 1)
    assert create(env, grant)["status"] == "AWAITING_PAYER"
    assert env.flitt.counts["/checkout/url"] == 1


def test_persisted_before_claim_and_dispatch(env):
    grant = env.grant()
    oid = grant["payload"]["operation_id"]
    # Open another connection: the record must be committed, not merely visible to its writer.
    observer = Store(env.tmp_path / "payments.db")
    env.wall.at_claim = lambda: assert_persisted(observer, oid)
    def before_dispatch(params):
        assert_persisted(observer, oid)
        assert env.wall.claims[-1][1] == {"revision_hash": "revision-hash"}
    env.flitt.before_dispatch = before_dispatch
    create(env, grant)


def assert_persisted(store, oid):
    assert store.get("operation", oid)
    assert store.db.one("SELECT record_id FROM nonces WHERE record_id=?", oid)


@pytest.mark.parametrize("unavailable", [False, True])
def test_claim_denied(env, unavailable):
    env.wall.claim_ok = False
    env.wall.fail_claim = unavailable
    record = create(env)
    assert record["status"] == "CANCELED_BEFORE_DISPATCH"
    assert not env.flitt.calls


def test_hosted_checkout_status_and_event(env):
    record = create(env)
    assert record["status"] == "AWAITING_PAYER"
    oid = record["operation_id"]
    params = env.flitt.calls[0][1]
    assert params["response_url"].endswith("/pay/return?op=" + oid)
    assert params["server_callback_url"].endswith("/pay/callback")
    assert params["lifetime"] == 900
    env.flitt.orders[oid]["order_status"] = "approved"
    response = env.client.post(f"/internal/operations/{oid}/refresh")
    assert response.json()["status"] == "PAID"
    env.service.deliver_outbox()
    assert [e for e in env.wall.events if e["status"] == "PAID"][0]["verified"] is True
    assert len(events(env, "PAID")) == 1


def test_decline_and_missing_card(env):
    assert create(env, env.grant(mode="saved_card"))["reason"] == "no_saved_card"
    assert not env.flitt.calls
    env.enroll()
    env.flitt.decline = True
    assert create(env, env.grant(mode="saved_card"))["status"] == "DECLINED"


@pytest.mark.parametrize("injected", [False, True])
def test_timeout_unknown_then_reconcile_never_redispatches(env, injected):
    env.enroll()
    grant = env.grant(mode="saved_card")
    if injected:
        assert env.client.post("/lab/faults", headers=GATEWAY_HEADERS,
                               json={"timeout_next_dispatch": True}).status_code == 200
    else:
        env.flitt.timeout_dispatch = True
    assert create(env, grant)["status"] == "UNKNOWN"
    assert create(env, grant)["status"] == "UNKNOWN"
    restarted = Payments(Store(env.tmp_path / "payments.db"), env.rail, env.wall, env.service.keys)
    restarted.reconcile()
    assert restarted.require("operation", grant["payload"]["operation_id"])["status"] == "PAID"
    assert env.flitt.counts["/recurring"] == 1


@pytest.mark.parametrize("field,value", [
    ("amount", None), ("amount", 99), ("currency", "USD"), ("actual_amount", 99),
    ("order_status", None), ("merchant_id", 9), ("order_id", "another_order"),
])
def test_incomplete_or_mismatched_status_never_paid(env, field, value):
    record = create(env)
    oid = record["operation_id"]
    env.flitt.orders[oid].update(order_status="approved")
    env.flitt.orders[oid][field] = value
    assert env.client.post(f"/internal/operations/{oid}/refresh").json()["status"] == "UNKNOWN"
    assert not events(env, "PAID")


def test_hosted_order_not_opened_and_expiry(env):
    record = create(env)
    oid = record["operation_id"]
    del env.flitt.orders[oid]
    assert env.service.refresh_operation(oid)["status"] == "AWAITING_PAYER"
    env.service.store.change("operation", oid, expires_local=time.time() - 1)
    env.service.reconcile()
    assert env.service.require("operation", oid)["status"] == "EXPIRED"


def test_refund_exceeds_remaining_and_success_replay(env):
    record = paid(env)
    oid = record["operation_id"]
    excessive = env.refund(oid, amount=101)
    response = env.client.post("/internal/refunds", json={"grant": excessive})
    assert response.status_code == 409 and response.json()["detail"]["code"] == "refund_exceeds_remaining"
    assert env.flitt.counts["/reverse/order_id"] == 0
    grant = env.refund(oid)
    def before_reverse(params):
        assert env.service.require("refund", grant["payload"]["refund_id"])["status"] == "REFUND_PENDING"
    env.flitt.before_dispatch = before_reverse
    response = env.client.post("/internal/refunds", json={"grant": grant})
    result = response.json()
    assert response.status_code == 200 and result["status"] == "REFUNDED"
    assert result["reversal_amount_before"] == 0 and result["reversal_amount_after"] == 50
    assert env.client.post("/internal/refunds", json={"grant": grant}).json() == result
    assert env.flitt.counts["/reverse/order_id"] == 1
    assert events(env, "REFUNDED")[0]["verified"] is True
    assert env.client.get(f"/internal/operations/{oid}").json()["refunded_amount"] == 50
    env.flitt.before_dispatch = None
    second = env.client.post("/internal/refunds", json={"grant": env.refund(oid)})
    assert second.json()["reversal_amount_before"] == 50 and second.json()["status"] == "REFUNDED"
    assert env.client.post("/internal/refunds", json={"grant": env.refund(oid, amount=1)}).status_code == 409


@pytest.mark.parametrize("mode,expected", [("processing", "REFUND_PENDING"), ("timeout", "REFUND_UNKNOWN"), ("declined", "REFUND_FAILED")])
def test_refund_requires_cumulative_confirmation(env, mode, expected):
    oid = paid(env)["operation_id"]
    env.flitt.reverse_mode = mode
    grant = env.refund(oid)
    result = env.client.post("/internal/refunds", json={"grant": grant}).json()
    assert result["status"] == expected
    if mode != "declined":
        # Pending amount remains reserved, including ambiguous transport outcomes.
        assert env.client.post("/internal/refunds", json={"grant": env.refund(oid, amount=51)}).status_code == 409
        env.flitt.orders[oid]["reversal_amount"] = 50
        env.service.reconcile()
        assert env.client.get("/internal/refunds/" + result["refund_id"]).json()["status"] == "REFUNDED"
        assert env.client.post("/internal/refunds", json={"grant": grant}).json()["status"] == "REFUNDED"
    assert env.flitt.counts["/reverse/order_id"] == 1


def test_refund_approval_without_reversal_is_not_success(env):
    oid = paid(env)["operation_id"]
    env.flitt.reverse_mode = "processing"
    grant = env.refund(oid)
    response = env.client.post("/internal/refunds", json={"grant": grant})
    env.flitt.orders[oid].pop("reversal_amount")
    env.service.reconcile()
    assert env.client.get("/internal/refunds/" + response.json()["refund_id"]).json()["status"] == "REFUND_UNKNOWN"
    assert not events(env, "REFUNDED")


def test_refund_uses_fresh_baseline_not_an_older_reversal(env):
    oid = paid(env)["operation_id"]
    env.flitt.orders[oid]["reversal_amount"] = 25
    result = env.client.post("/internal/refunds", json={"grant": env.refund(oid)}).json()
    assert result["status"] == "REFUNDED"
    assert result["reversal_amount_before"] == 25 and result["reversal_amount_after"] == 75


def test_refund_preflight_missing_or_exhausted_amount_never_dispatches(env):
    oid = paid(env)["operation_id"]
    env.flitt.orders[oid].pop("reversal_amount")
    result = env.client.post("/internal/refunds", json={"grant": env.refund(oid)}).json()
    assert result["status"] == "REFUND_FAILED"
    env.flitt.orders[oid]["reversal_amount"] = 75
    assert env.client.post("/internal/refunds", json={"grant": env.refund(oid)}).status_code == 409
    assert not env.flitt.counts["/reverse/order_id"]


def test_refund_invalid_grants_and_conflicts(env):
    oid = paid(env)["operation_id"]
    for changes in ({"aud": "merchant"}, {"expires_at": 1}, {"flitt_merchant_id": 7}):
        response = env.client.post("/internal/refunds", json={"grant": env.refund(oid, **changes)})
        assert response.status_code == 403
    grant = env.refund(oid)
    assert env.client.post("/internal/refunds", json={"grant": grant}).json()["status"] == "REFUNDED"
    replayed_nonce = env.refund(oid, nonce=grant["payload"]["nonce"])
    assert env.client.post("/internal/refunds", json={"grant": replayed_nonce}).status_code == 403
    conflicting = env.refund(oid, refund_id=grant["payload"]["refund_id"], amount=20)
    assert env.client.post("/internal/refunds", json={"grant": conflicting}).status_code == 409
    assert env.flitt.counts["/reverse/order_id"] == 1


def test_callback_inbox_first_bad_signature(env):
    oid = create(env)["operation_id"]
    callback = {**env.flitt.orders[oid], "order_status": "approved", "signature": "bad"}
    before = env.flitt.counts["/status/order_id"]
    assert env.client.post("/pay/callback", json=callback).status_code == 200
    row = env.service.store.db.one("SELECT * FROM inbox")
    assert json.loads(row["raw"])["signature"] == "bad" and row["result"] == "bad_signature"
    assert env.flitt.counts["/status/order_id"] == before
    assert env.service.require("operation", oid)["status"] == "AWAITING_PAYER"


@pytest.mark.parametrize("form", [False, True])
def test_callback_only_status_confirms_and_duplicate_one_event(env, form):
    oid = create(env)["operation_id"]
    callback = {**env.flitt.orders[oid], "order_status": "approved"}
    callback["signature"] = flitt_signature("test", callback)
    def send():
        if form:
            return env.client.post("/pay/callback", content=urlencode(callback), headers={"content-type": "application/x-www-form-urlencoded"})
        return env.client.post("/pay/callback", json={"response": callback})
    assert send().status_code == 200
    assert env.service.require("operation", oid)["status"] == "AWAITING_PAYER"
    env.flitt.orders[oid]["order_status"] = "approved"
    send()
    send()
    assert env.service.require("operation", oid)["status"] == "PAID"
    assert len(events(env, "PAID")) == 1
    assert env.flitt.counts["/status/order_id"] == 3
    # An old provider state must not roll a confirmed payment backward.
    env.flitt.orders[oid]["order_status"] = "processing"
    send()
    assert env.service.require("operation", oid)["status"] == "PAID"


def test_callback_identity_mismatch_no_status_call(env):
    oid = create(env)["operation_id"]
    callback = {**env.flitt.orders[oid], "amount": 1}
    callback["signature"] = flitt_signature("test", callback)
    env.client.post("/pay/callback", json=callback)
    assert not env.flitt.counts["/status/order_id"]


def test_outbox_retries_same_event_id_until_2xx(env):
    paid(env)
    env.wall.fail_events = True
    env.service.deliver_outbox()
    assert env.service.store.db.one("SELECT delivered FROM outbox")["delivered"] == 0
    env.wall.fail_events = False
    env.service.deliver_outbox()
    first_count = len(env.wall.events)
    env.service.deliver_outbox()
    assert len(env.wall.events) == first_count
    assert env.wall.events[0]["event_id"] == env.wall.events[1]["event_id"]


def test_enrollment_return_and_forget(env):
    assert env.client.get("/internal/enrollments/giorgi").json() == {"status": "NONE", "card_mask": None}
    response = env.client.post("/internal/enrollments", json={"payer_id": "giorgi"})
    record = response.json()
    eid = record["enrollment_id"]
    params = env.flitt.calls[0][1]
    assert params["verification"] == params["required_rectoken"] == "Y"
    assert params["amount"] == 100 and params["response_url"].endswith("?enr=" + eid)
    assert env.client.post("/internal/enrollments", json={"payer_id": "giorgi"}).json() == record
    assert env.flitt.counts["/checkout/url"] == 1
    env.flitt.orders[eid].update(order_status="reversed", rectoken="very_private_rectoken", reversal_amount=100)
    returned = env.client.post(f"/pay/return?enr={eid}", follow_redirects=False)
    assert returned.status_code == 303 and returned.headers["location"] == "/payer?enrolled=1"
    assert env.client.get("/internal/enrollments/giorgi").json() == {"status": "ACTIVE", "card_mask": "444455XXXXXX6666"}
    assert "very_private" not in json.dumps(events(env, "ACTIVE"))
    env.client.delete("/internal/enrollments/giorgi")
    env.client.get(f"/pay/return?enr={eid}", follow_redirects=False)
    assert env.client.get("/internal/enrollments/giorgi").json()["status"] == "NONE"
    assert env.service.require("enrollment", eid)["rectoken"] is None


def test_browser_return_ignores_claimed_paid_status(env):
    oid = create(env)["operation_id"]
    response = env.client.get(f"/pay/return?op={oid}&order_status=approved", follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/payer"
    assert env.service.require("operation", oid)["status"] == "AWAITING_PAYER"


def test_lab_reset_auth_and_force(env):
    create(env)
    assert env.client.post("/lab/reset", json={"force": True}).status_code == 401
    assert env.client.post("/lab/reset", headers=GATEWAY_HEADERS, json={"force": False}).status_code == 409
    assert env.client.post("/lab/reset", headers=GATEWAY_HEADERS, json={"force": True}).status_code == 200
    assert not env.service.store.list("operation")
    assert not env.service.store.db.all("SELECT * FROM outbox")
    assert not env.service.store.db.all("SELECT * FROM nonces")


@pytest.mark.parametrize("credentials", [
    {"merchant_id": 1, "secret": "test", "mode": "sandbox"},
    {"merchant_id": 1549901, "secret": "production", "mode": "sandbox"},
    {"merchant_id": 1549901, "secret": "test", "mode": "production"},
])
def test_sandbox_guard_startup_and_every_call(env, credentials):
    with pytest.raises(SandboxRefused):
        FlittClient(credentials, transport=httpx.MockTransport(env.flitt))
    env.rail.credentials = credentials
    with pytest.raises(SandboxRefused):
        env.rail.status("anything")
    assert create(env)["reason"] == "production_credentials_refused"
    assert not env.flitt.calls
    with pytest.raises(SandboxRefused):
        with TestClient(create_app(service=env.service, secrets=env.sec)):
            pass


def test_bad_provider_signature_is_unknown(env):
    env.flitt.bad_signature = True
    assert create(env)["status"] == "UNKNOWN"
    with pytest.raises(FlittError):
        env.rail.status("anything")


def test_health_auth_and_disabled_reconciler(env):
    assert env.client.get("/health").json() == {"ok": True, "service": "payments"}
    assert env.app.state.reconciler_task is None
    assert env.client.get("/internal/operations/x", headers={"X-Ojakhi-Service-Token": "bad"}).status_code == 401
    assert env.client.post("/internal/operations", headers=GATEWAY_HEADERS, json={"grant": env.grant()}).status_code == 401


def test_lifespan_worker_starts_and_stops(env, monkeypatch):
    import threading
    ran = threading.Event()
    monkeypatch.setenv("OJK_RECONCILER", "1")
    monkeypatch.setattr(env.service, "reconcile", ran.set)
    app = create_app(service=env.service, secrets=env.sec)
    with TestClient(app):
        assert ran.wait(2)
        assert app.state.reconciler_task is not None
    assert app.state.reconciler_task.done()


def test_smoke_redacts_tokens_and_signature_strings():
    output = redacted({"response": {"rectoken": "abcd_secret", "response_signature_string": "test|abcd_secret", "signature": "sig"}})
    assert output == {"response": {"rectoken": "abcd…"}}
