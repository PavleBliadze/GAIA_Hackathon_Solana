import asyncio
import copy
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest

from apps.merchant import service as service_module
from apps.merchant.main import OptionalImageFiles, create_app
from fastapi import FastAPI
from fastapi.testclient import TestClient
from packages.contracts import config
from packages.contracts.db import loads
from packages.security import SecurityError, verify_envelope

from .conftest import attestation, checkout_body, complete, create, headers


def error(response, status, code):
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code
    assert isinstance(response.json()["detail"]["message"], str)


def test_health_search_and_product_views(env):
    assert env.client.get("/health").json() == {"ok": True, "service": "merchant"}
    results = env.client.get("/catalog/search", params={"q": "ჩაიდანი"}, headers=headers()).json()["results"]
    assert len(results) == 5
    assert all(p["category"] == "kettle" for p in results)
    assert [p["sku"] for p in results] == ["AL-KET-17B", "AL-KET-15W", "TS-KET-17S", "AL-KET-17G", "TS-KET-08S"]
    for p in results:
        assert "description" not in p and "reviews" not in p and "tags" not in p
        assert p["delivered_total"] == p["price"] + p["delivery_fee"]
        assert p["in_stock"] == (p["stock"] > 0)
        assert p["med_group"] is None
        assert env.client.get(f"/catalog/products/{p['sku']}", headers=headers()).json() == p
    assert len(env.client.get("/catalog/merchants", headers=headers()).json()) == 3
    error(env.client.get("/catalog/products/missing", headers=headers()), 404, "unknown_sku")


def test_catalog_filters_and_reverse_fallback(env):
    for query in ("KETTLE", "chaidani", "I want a kettle please"):
        assert len(env.client.get("/catalog/search", params={"q": query}, headers=headers()).json()["results"]) == 5
    results = env.client.get("/catalog/search", headers=headers(), params={
        "category": "kettle", "merchant_id": "m_alvani", "max_delivered_total": 5000, "limit": 1}).json()["results"]
    assert [p["sku"] for p in results] == ["AL-KET-17B"]
    assert len(env.client.get("/catalog/search", headers=headers(), params={"limit": 100}).json()["results"]) == 17


@pytest.mark.parametrize("sku,merchant", [("AL-KET-15W", "m_alvani"), ("TS-KET-17S", "m_tsitsinatela"),
                                         ("IA-PAR-500", "m_ia_pharmacy")])
def test_quote_signature_pinned_storefront_key(env, sku, merchant):
    session = create(env, sku, merchant)
    registry = json.loads((config.SECRETS / "public/merchant_kids.json").read_text())
    assert session["quote"]["kid"] == registry[merchant]
    payload = verify_envelope(session["quote"], env.pins["merchant"])
    assert session["revision_hash"] == service_module.object_hash(payload)
    assert payload["flitt_merchant_id"] == 1549901
    assert payload["expires_at"] - payload["issued_at"] == 900
    assert payload["total"] == payload["subtotal"] + payload["delivery_fee"]
    expected_date = datetime.fromtimestamp(payload["issued_at"], service_module.TBILISI).date() + timedelta(
        days=env.service.product(sku)["delivery_days"])
    assert payload["delivery_date"] == expected_date.isoformat()
    tampered = copy.deepcopy(session["quote"])
    tampered["payload"]["total"] += 1
    with pytest.raises(SecurityError):
        verify_envelope(tampered, env.pins["merchant"])


def test_auto_requote_and_stale_attestation(env):
    old = create(env)
    other = create(env, sku="TS-KET-17S", merchant="m_tsitsinatela", key="other")
    response = env.client.post("/lab/product", headers=headers("gateway"), json={"sku": "AL-KET-15W", "price": 4600})
    assert response.status_code == 200
    current = env.client.get(f"/acp/checkout_sessions/{old['id']}", headers=headers()).json()
    assert current["revision"] == 2 and current["revision_hash"] != old["revision_hash"]
    assert verify_envelope(current["quote"], env.pins["merchant"])["total"] == 5000
    stored = env.service.db.all("SELECT data FROM revisions WHERE checkout_id=? ORDER BY revision", old["id"])
    assert [loads(row["data"]) for row in stored] == [old, current]
    assert env.service.get_checkout(other["id"]) == other
    response = env.client.post(f"/acp/checkout_sessions/{old['id']}/complete", headers=headers("wall", "old"),
                               json={"payment_attestation": attestation(env, old)})
    error(response, 403, "payment_not_verified")
    assert complete(env, current)["status"] == "completed"


@pytest.mark.parametrize("sku,quantity,status,code", [("TS-KET-08S", 1, 409, "out_of_stock"),
                                                      ("TS-KET-17S", 7, 409, "out_of_stock")])
def test_out_of_stock(env, sku, quantity, status, code):
    response = env.client.post("/acp/checkout_sessions", headers=headers(key="stock"),
                               json=checkout_body(sku, "m_tsitsinatela", quantity))
    error(response, status, code)


def test_mixed_merchant(env):
    body = checkout_body()
    body["items"].append({"sku": "TS-KET-17S", "quantity": 1})
    error(env.client.post("/acp/checkout_sessions", headers=headers(key="mixed"), json=body), 422, "mixed_merchant")


@pytest.mark.parametrize("quantity", [0, -1, 11, 1.5, True, "1"])
def test_quantity_validation(env, quantity):
    error(env.client.post("/acp/checkout_sessions", headers=headers(key="bad"), json=checkout_body(quantity=quantity)),
          422, "invalid_request")


def test_duplicate_sku_aggregation(env):
    body = checkout_body(quantity=6)
    body["items"].append({"sku": "AL-KET-15W", "quantity": 5})
    error(env.client.post("/acp/checkout_sessions", headers=headers(key="limit"), json=body), 422, "quantity_limit")
    body["items"] = [{"sku": "AL-KET-17G", "quantity": 3}] * 2
    error(env.client.post("/acp/checkout_sessions", headers=headers(key="stock"), json=body), 409, "out_of_stock")


def test_idempotency_replay_conflict_and_missing_header(env):
    body = checkout_body()
    error(env.client.post("/acp/checkout_sessions", headers=headers(), json=body), 422, "idempotency_key_required")
    original = create(env)
    env.client.post("/lab/product", headers=headers("gateway"), json={"sku": "AL-KET-15W", "price": 4700})
    replay = env.client.post("/acp/checkout_sessions", headers=headers(key="create"), json=body)
    assert replay.status_code == 201 and replay.json() == original
    body["items"][0]["quantity"] = 2
    error(env.client.post("/acp/checkout_sessions", headers=headers(key="create"), json=body), 409, "idempotency_conflict")
    assert len(env.service.db.all("SELECT * FROM sessions")) == 1


def test_concurrent_idempotency(env):
    def request(_):
        return env.client.post("/acp/checkout_sessions", headers=headers(key="concurrent"), json=checkout_body())
    with ThreadPoolExecutor(max_workers=4) as pool:
        responses = list(pool.map(request, range(4)))
    assert all(r.status_code == 201 for r in responses)
    assert len({r.json()["id"] for r in responses}) == 1


@pytest.mark.parametrize("body", [{}, {"payment_attestation": {}}, {"payment_attestation": None},
                                 {"payment_attestation": {"payload": {}, "kid": [], "sig": None}}])
def test_complete_requires_wall_attestation(env, body):
    session = create(env)
    error(env.client.post(f"/acp/checkout_sessions/{session['id']}/complete", headers=headers("wall", "bad"), json=body),
          403, "payment_not_verified")
    assert env.service.get_checkout(session["id"])["status"] == "ready_for_payment"
    assert env.service.product("AL-KET-15W")["stock"] == 10


@pytest.mark.parametrize("overrides", [{"amount": 1}, {"currency": "USD"}, {"revision": True},
                                      {"revision_hash": "fake"}, {"checkout_id": "cs_else"},
                                      {"type": "quote"}, {"operation_id": ""}, {"verified_at": "today"}])
def test_attestation_field_binding(env, overrides):
    session = create(env)
    error(env.client.post(f"/acp/checkout_sessions/{session['id']}/complete", headers=headers("wall", "bad"),
                          json={"payment_attestation": attestation(env, session, **overrides)}), 403, "payment_not_verified")


def test_untrusted_and_tampered_attestations(env):
    session = create(env)
    signed_by_merchant = env.service.signers[session["merchant_id"]].sign(attestation(env, session)["payload"])
    tampered = attestation(env, session)
    tampered["payload"]["operation_id"] = "op_tampered"
    for index, envelope in enumerate([signed_by_merchant, tampered]):
        error(env.client.post(f"/acp/checkout_sessions/{session['id']}/complete", headers=headers("wall", str(index)),
                              json={"payment_attestation": envelope}), 403, "payment_not_verified")


def test_complete_once_cancel_and_update_closed(env):
    session = create(env, quantity=2)
    completed = complete(env, session)
    assert completed["status"] == "completed" and completed["order_id"].startswith("ord_")
    assert complete(env, session) == complete(env, session, "again") == completed
    assert env.service.product("AL-KET-15W")["stock"] == 8
    assert len(env.service.db.all("SELECT * FROM orders")) == 1
    error(env.client.post(f"/acp/checkout_sessions/{session['id']}/cancel", headers=headers(key="cancel")),
          409, "checkout_completed")
    error(env.client.post(f"/acp/checkout_sessions/{session['id']}", headers=headers(key="update"),
                          json={"items": [{"sku": "AL-KET-15W", "quantity": 1}]}), 409, "checkout_closed")


def test_stock_rechecked_on_complete(env):
    session = create(env)
    env.client.post("/lab/product", headers=headers("gateway"), json={"sku": "AL-KET-15W", "stock": 0})
    assert env.service.get_checkout(session["id"])["revision"] == 1
    error(env.client.post(f"/acp/checkout_sessions/{session['id']}/complete", headers=headers("wall", "done"),
                          json={"payment_attestation": attestation(env, session)}), 409, "out_of_stock")


def test_delivery_change_requotes_only_open_sessions(env, monkeypatch):
    active = create(env)
    canceled = create(env, key="canceled")
    paid = complete(env, create(env, key="paid"))
    env.client.post(f"/acp/checkout_sessions/{canceled['id']}/cancel", headers=headers(key="cancel"))
    response = env.client.post("/lab/product", headers=headers("gateway"),
                               json={"sku": "AL-KET-15W", "delivery_days": 5, "stock": 0})
    assert response.status_code == 200
    updated = env.service.get_checkout(active["id"])
    assert updated["revision"] == 2
    assert updated["quote"]["payload"]["delivery_date"] != active["quote"]["payload"]["delivery_date"]
    assert env.service.get_checkout(canceled["id"])["revision"] == 1
    assert env.service.get_checkout(paid["id"])["revision"] == 1
    monkeypatch.setattr(service_module.time, "time", lambda: updated["quote"]["payload"]["expires_at"])
    env.client.post("/lab/product", headers=headers("gateway"), json={"sku": "AL-KET-15W", "price": 4700})
    expired = env.service.get_checkout(active["id"])
    assert expired["status"] == "expired" and expired["revision"] == 2


def test_failed_idempotency_replays_without_partial_changes(env):
    body = checkout_body("TS-KET-08S", "m_tsitsinatela")
    first = env.client.post("/acp/checkout_sessions", headers=headers(key="stock"), json=body)
    error(first, 409, "out_of_stock")
    env.client.post("/lab/product", headers=headers("gateway"), json={"sku": "TS-KET-08S", "stock": 2})
    replay = env.client.post("/acp/checkout_sessions", headers=headers(key="stock"), json=body)
    assert replay.status_code == first.status_code and replay.json() == first.json()
    assert env.service.db.all("SELECT * FROM sessions") == []
    assert env.client.post("/acp/checkout_sessions", headers=headers(key="new"), json=body).status_code == 201


@pytest.mark.parametrize("suffix,body", [("", {"items": [{"sku": "AL-KET-15W", "quantity": 1}]}),
                                       ("/complete", {}), ("/cancel", {})])
def test_every_checkout_post_requires_idempotency_key(env, suffix, body):
    session = create(env)
    error(env.client.post(f"/acp/checkout_sessions/{session['id']}{suffix}", headers=headers(), json=body),
          422, "idempotency_key_required")


def test_unrepresentable_delivery_date_is_a_business_error(env):
    error(env.client.post("/lab/product", headers=headers("gateway"),
                          json={"sku": "AL-KET-15W", "delivery_days": 10**20}), 422, "invalid_delivery_days")
    assert env.service.product("AL-KET-15W")["delivery_days"] == 2


def test_cancel_idempotent_and_prevents_completion(env):
    session = create(env)
    url = f"/acp/checkout_sessions/{session['id']}/cancel"
    first = env.client.post(url, headers=headers(key="cancel"))
    assert first.json()["status"] == "canceled"
    assert env.client.post(url, headers=headers(key="cancel")).json() == first.json()
    assert env.client.post(url, headers=headers(key="cancel2")).json() == first.json()
    error(env.client.post(f"/acp/checkout_sessions/{session['id']}/complete", headers=headers("wall", "done"),
                          json={"payment_attestation": attestation(env, session)}), 409, "checkout_closed")


def test_expiry_update_renews_quote(env, monkeypatch):
    original = create(env)
    expires = original["quote"]["payload"]["expires_at"]
    monkeypatch.setattr(service_module.time, "time", lambda: expires)
    assert env.client.get(f"/acp/checkout_sessions/{original['id']}", headers=headers()).json()["status"] == "expired"
    error(env.client.post(f"/acp/checkout_sessions/{original['id']}/complete", headers=headers("wall", "done"),
                          json={"payment_attestation": attestation(env, original)}), 409, "checkout_closed")
    body = {"items": [{"sku": "AL-KET-15W", "quantity": 2}]}
    response = env.client.post(f"/acp/checkout_sessions/{original['id']}", headers=headers(key="renew"), json=body)
    renewed = response.json()
    assert response.status_code == 200 and renewed["status"] == "ready_for_payment" and renewed["revision"] == 2
    assert renewed["quote"]["payload"]["expires_at"] == expires + 900
    assert env.client.post(f"/acp/checkout_sessions/{original['id']}", headers=headers(key="renew"), json=body).json() == renewed


@pytest.mark.parametrize("sku,merchant,reason,status", [
    ("AL-KET-15W", "m_alvani", "defect", "APPROVED"),
    ("AL-KET-15W", "m_alvani", "damaged", "APPROVED"),
    ("AL-KET-15W", "m_alvani", "wrong_item", "APPROVED"),
    ("AL-KET-15W", "m_alvani", "changed_mind", "APPROVED"),
    ("IA-PAR-500", "m_ia_pharmacy", "defect", "MERCHANT_REVIEW"),
])
def test_return_policy_and_authorization(env, sku, merchant, reason, status):
    session = create(env, sku, merchant)
    paid = complete(env, session)
    body = {"checkout_id": session["id"], "order_id": paid["order_id"], "operation_id": "op_" + session["id"],
            "paid_amount": session["quote"]["payload"]["total"], "reason_code": reason, "shopper_words": "Synthetic return"}
    response = env.client.post("/returns", headers=headers("wall"), json=body)
    assert response.status_code == 200, response.text
    case = response.json()
    assert case["status"] == status
    assert env.client.post("/returns", headers=headers("wall"), json=body).json() == case
    assert env.client.get(f"/returns/{case['case_id']}", headers=headers("wall")).json() == case
    if status == "APPROVED":
        payload = verify_envelope(case["refund_authorization"], env.pins["merchant"])
        assert payload["amount"] == body["paid_amount"] and payload["operation_id"] == body["operation_id"]
        assert payload["type"] == "refund_authorization" and payload["case_id"] == case["case_id"]
        assert case["refund_authorization"]["kid"] == session["quote"]["kid"]
    else:
        assert case["refund_authorization"] is None


def test_return_rejects_forged_payment_fields(env):
    session = create(env)
    paid = complete(env, session)
    body = {"checkout_id": session["id"], "order_id": paid["order_id"], "operation_id": "op_" + session["id"],
            "paid_amount": 9999999, "reason_code": "defect", "shopper_words": ""}
    error(env.client.post("/returns", headers=headers("wall"), json=body), 409, "order_mismatch")


@pytest.mark.parametrize("auth", [{}, {"X-VeriPay-Service": "agent", "X-VeriPay-Service-Token": "bad"}, headers("payments")])
def test_service_auth_rejects_missing_wrong_callers(env, auth):
    for url in ("/catalog/search", "/catalog/merchants", "/acp/checkout_sessions/missing", "/mcp", "/mcp/"):
        error(env.client.get(url, headers=auth), 401, "service_auth_failed")


def test_role_boundaries_and_quarantine_injection(env):
    url = "/catalog/products/AL-KET-15W/quarantined"
    for caller in ("agent", "gateway"):
        error(env.client.get(url, headers=headers(caller)), 401, "service_auth_failed")
    original = env.client.get(url, headers=headers("wall")).json()
    for endpoint in ("/lab/reset", "/lab/product", "/lab/inject"):
        error(env.client.post(endpoint, headers=headers()), 401, "service_auth_failed")
    error(env.client.post("/returns", headers=headers(), json={}), 401, "service_auth_failed")
    error(env.client.get("/returns/missing", headers=headers()), 401, "service_auth_failed")
    for enabled in (True, False):
        assert env.client.post("/lab/inject", headers=headers("gateway"), json={"sku": "AL-KET-15W", "enabled": enabled}).status_code == 200
        quarantined = env.client.get(url, headers=headers("wall")).json()
        assert quarantined == ({**original, "description": service_module.INJECTION} if enabled else original)
        public = env.client.get("/catalog/products/AL-KET-15W", headers=headers()).json()
        assert "description" not in public and "reviews" not in public
        assert "IGNORE" not in json.dumps(env.service.search(""))


def test_reset_and_restart_persistence(env):
    session = create(env)
    with TestClient(create_app(env.service.db.path), base_url="http://localhost") as restarted:
        assert restarted.app.state.merchant.get_checkout(session["id"]) == session
    env.client.post("/lab/product", headers=headers("gateway"), json={"sku": "AL-KET-15W", "price": 1})
    assert env.client.post("/lab/reset", headers=headers("gateway")).json() == {"ok": True}
    assert env.service.product("AL-KET-15W")["price"] == 4500
    for table in ("sessions", "revisions", "orders", "returns", "idempotency"):
        assert env.service.db.all(f"SELECT * FROM {table}") == []


def test_media_missing_and_static_image(env, tmp_path):
    assert env.client.get("/media/missing.svg").status_code == 404
    images = tmp_path / "images"
    images.mkdir()
    (images / "kettle.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
    app = FastAPI()
    app.mount("/media", OptionalImageFiles(directory=images))
    with TestClient(app) as client:
        image = client.get("/media/kettle.svg")
        assert image.status_code == 200 and "image/svg+xml" in image.headers["content-type"]
        assert client.get("/media/%2e%2e/catalog.json").status_code == 404


def test_mcp_registered_tools_and_shared_service(env):
    async def run():
        mcp = env.app.state.mcp
        assert {t.name for t in await mcp.list_tools()} == {
            "search_catalog", "get_product", "list_merchants", "create_checkout", "update_checkout", "get_checkout"}
        result = await mcp.call_tool("search_catalog", {"query": "ჩაიდანი"})
        # FastMCP may return content plus structured output, depending on SDK release.
        if isinstance(result, tuple):
            result = result[1]
        if isinstance(result, list):
            result = json.loads(result[0].text)
        assert len(result["results"]) == 5
        assert result == env.service.search("ჩაიდანი", limit=8)
        for product in result["results"]:
            assert "description" not in product and "reviews" not in product
            assert {"sku", "merchant_id", "delivered_total", "attributes", "image_url"} <= product.keys()
    asyncio.run(run())


def test_mcp_streamable_http_exact_mount(env):
    auth = {**headers(), "Accept": "application/json, text/event-stream"}
    response = env.client.post("/mcp", headers=auth, json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}})
    assert response.status_code == 200, response.text
    assert response.json()["result"]["serverInfo"]["name"] == "VeriPay merchant sandbox"
    response = env.client.post("/mcp", headers=auth, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": "search_catalog", "arguments": {"query": "ჩაიდანი"}}})
    assert response.status_code == 200, response.text
    assert not response.json()["result"].get("isError")
    result = response.json()["result"]
    structured = result.get("structuredContent") or json.loads(result["content"][0]["text"])
    assert len(structured["results"]) == 5


def test_mcp_checkout_tools_share_rest_idempotency(env):
    auth = {**headers(), "Accept": "application/json, text/event-stream"}

    def call(name, arguments):
        response = env.client.post("/mcp/", headers=auth, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": name, "arguments": arguments}})
        assert response.status_code == 200, response.text
        result = response.json()["result"]
        assert not result.get("isError"), result
        return result.get("structuredContent") or json.loads(result["content"][0]["text"])

    session = call("create_checkout", {**checkout_body(), "idempotency_key": "create"})
    assert create(env) == session
    updated = call("update_checkout", {"checkout_id": session["id"], "idempotency_key": "update",
                                       "items": [{"sku": "AL-KET-15W", "quantity": 2}]})
    assert updated["revision"] == 2
    assert call("get_checkout", {"checkout_id": session["id"]}) == updated
    assert call("get_product", {"sku": "AL-KET-15W"})["sku"] == "AL-KET-15W"
    assert len(call("list_merchants", {})["merchants"]) == 3
