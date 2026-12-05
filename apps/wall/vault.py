"""Authenticated at-rest encryption inside the trusted Wall, not a new service."""
import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from packages.contracts.config import ServiceSecrets
from packages.security import b64u, b64u_decode

PREFIX = "enc:v1:"


def seal(value: dict, tenant: str) -> str:
    key = b64u_decode(ServiceSecrets("wall").text("privacy_key"))
    nonce = os.urandom(12)
    encrypted = AESGCM(key).encrypt(nonce, json.dumps(value, ensure_ascii=False).encode(), f"mandate:{tenant}:v1".encode())
    return PREFIX + b64u(nonce + encrypted)


def open_doc(value: str, tenant: str) -> dict:
    if not value.startswith(PREFIX):  # migration of existing local demo data
        return json.loads(value)
    raw = b64u_decode(value[len(PREFIX):])
    key = b64u_decode(ServiceSecrets("wall").text("privacy_key"))
    return json.loads(AESGCM(key).decrypt(raw[:12], raw[12:], f"mandate:{tenant}:v1".encode()))


def migrate(db) -> None:
    with db.tx() as c:
        for row in c.execute("SELECT tenant_id,doc FROM mandates").fetchall():
            if not row["doc"].startswith(PREFIX):
                c.execute("UPDATE mandates SET doc=? WHERE tenant_id=?", (seal(json.loads(row["doc"]), row["tenant_id"]), row["tenant_id"]))
