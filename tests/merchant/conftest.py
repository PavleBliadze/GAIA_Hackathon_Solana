from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from apps.merchant.main import create_app
from packages.contracts import config
from packages.security import Signer, generate_keypair, key_id_for, token_hash


TOKENS = {name: f"synthetic-test-{name}" for name in ("firewall", "wall", "gateway")}


def headers(caller="firewall", key=None):
    result = {"X-VeriPay-Service": caller, "X-VeriPay-Service-Token": TOKENS.get(caller, "wrong")}
    if key is not None:
        result["Idempotency-Key"] = key
    return result


@pytest.fixture
def env(tmp_path, monkeypatch):
    private, public = generate_keypair()
    kid = key_id_for(public)
    pins = {**config.public_keys(), "wall": {kid: public}}
    monkeypatch.setattr(config, "public_keys", lambda: pins)

    class TestSecrets(config.ServiceSecrets):
        @property
        def allowed_callers(self):
            return {name: token_hash(token) for name, token in TOKENS.items()}

    app = create_app(tmp_path / "merchant.db", TestSecrets("merchant"))
    with TestClient(app, base_url="http://localhost:8102") as client:
        yield SimpleNamespace(client=client, app=app, service=app.state.merchant,
                              signer=Signer(private, kid), pins=pins)


def checkout_body(sku="AL-KET-15W", merchant="m_alvani", quantity=1):
    return {"merchant_id": merchant, "items": [{"sku": sku, "quantity": quantity}],
            "buyer_ref": "t_nino", "address_version": "addr_nino_v1"}


def create(env, sku="AL-KET-15W", merchant="m_alvani", key="create", quantity=1):
    response = env.client.post("/acp/checkout_sessions", json=checkout_body(sku, merchant, quantity),
                               headers=headers(key=key))
    assert response.status_code == 201, response.text
    return response.json()


def attestation(env, checkout, **overrides):
    payload = {"type": "payment_attestation", "checkout_id": checkout["id"],
               "revision": checkout["revision"], "revision_hash": checkout["revision_hash"],
               "operation_id": "op_" + checkout["id"], "amount": checkout["quote"]["payload"]["total"],
               "currency": "GEL", "verified_at": checkout["quote"]["payload"]["issued_at"]}
    payload.update(overrides)
    return env.signer.sign(payload)


def complete(env, checkout, key="complete"):
    response = env.client.post(f"/acp/checkout_sessions/{checkout['id']}/complete",
                               headers=headers("wall", key),
                               json={"payment_attestation": attestation(env, checkout)})
    assert response.status_code == 200, response.text
    return response.json()
