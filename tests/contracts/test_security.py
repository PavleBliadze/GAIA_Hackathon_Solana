import pytest
from packages.security import (Signer, generate_keypair, key_id_for, verify_envelope, object_hash,
    canonical_json, SecurityError, flitt_signature, flitt_verify, check_service, token_hash)


def test_canonical_georgian_and_sorting():
    assert canonical_json({"b": 1, "a": "ჩაიდანი"}) == '{"a":"ჩაიდანი","b":1}'.encode("utf-8")


def test_floats_rejected():
    with pytest.raises(SecurityError):
        canonical_json({"amount": 49.0})


def test_sign_verify_and_tamper():
    priv, pub = generate_keypair(); kid = key_id_for(pub)
    env = Signer(priv, kid).sign({"total": 4900, "title": "ჩაიდანი"})
    assert verify_envelope(env, {kid: pub})["total"] == 4900
    env["payload"]["total"] = 100
    with pytest.raises(SecurityError):
        verify_envelope(env, {kid: pub})


def test_unpinned_key_rejected():
    priv, pub = generate_keypair(); kid = key_id_for(pub)
    env = Signer(priv, kid).sign({"a": 1})
    _, other = generate_keypair()
    with pytest.raises(SecurityError):
        verify_envelope(env, {key_id_for(other): other})


def test_flitt_signature_known_vector():
    p = {"order_id": "x1", "merchant_id": 1549901, "order_desc": "d", "currency": "GEL", "amount": 100, "empty": ""}
    # test|100|GEL|1549901|d|x1  (sorted keys: amount,currency,merchant_id,order_desc,order_id; empty skipped)
    import hashlib
    assert flitt_signature("test", p) == hashlib.sha1(b"test|100|GEL|1549901|d|x1").hexdigest()
    p["signature"] = flitt_signature("test", p)
    assert flitt_verify("test", p)
    p["amount"] = 999
    assert not flitt_verify("test", p)


def test_service_auth():
    allowed = {"wall": token_hash("tok")}
    assert check_service({"X-VeriPay-Service": "wall", "X-VeriPay-Service-Token": "tok"}, allowed) == "wall"
    with pytest.raises(SecurityError):
        check_service({"X-VeriPay-Service": "wall", "X-VeriPay-Service-Token": "bad"}, allowed)
    with pytest.raises(SecurityError):
        check_service({"X-VeriPay-Service": "agent", "X-VeriPay-Service-Token": "tok"}, allowed)
