"""Shared security primitives. Pure functions, no service state.

- canonical JSON (sorted keys, no whitespace, UTF-8, floats forbidden)
- SHA-256 hashing of canonical objects
- Ed25519 signing / verification of canonical objects (signed envelopes)
- service-to-service authentication (per-service token, callee stores only hashes)
- Flitt request/callback signature (SHA-1 over "secret|v1|v2|..." of sorted non-empty values)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets as _secrets
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives import serialization


class SecurityError(Exception):
    """Raised when a signature, schema or authentication check fails."""


# ---------------------------------------------------------------- canonical JSON

def _reject_floats(obj: Any) -> None:
    if isinstance(obj, float):
        raise SecurityError("floats are not allowed in signed objects; use integer tetri")
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str):
                raise SecurityError("object keys must be strings")
            _reject_floats(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _reject_floats(v)


def canonical_json(obj: Any) -> bytes:
    _reject_floats(obj)
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def object_hash(obj: Any) -> str:
    """sha256 over canonical JSON, hex."""
    return sha256_hex(canonical_json(obj))


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64u_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ---------------------------------------------------------------- Ed25519

def generate_keypair() -> tuple[str, str]:
    """Returns (private_b64u, public_b64u) raw 32-byte keys."""
    sk = Ed25519PrivateKey.generate()
    priv = sk.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return b64u(priv), b64u(pub)


def key_id_for(public_b64u: str) -> str:
    return "k_" + sha256_hex(b64u_decode(public_b64u))[:16]


class Signer:
    def __init__(self, private_b64u: str, key_id: str):
        self._sk = Ed25519PrivateKey.from_private_bytes(b64u_decode(private_b64u))
        self.key_id = key_id

    def sign(self, payload: dict) -> dict:
        """Returns a signed envelope {"payload": ..., "kid": ..., "sig": ...}."""
        sig = self._sk.sign(canonical_json(payload))
        return {"payload": payload, "kid": self.key_id, "sig": b64u(sig)}


def verify_envelope(envelope: dict, trusted_keys: dict[str, str]) -> dict:
    """Verify a signed envelope against pinned keys {kid: public_b64u}. Returns payload or raises."""
    if not isinstance(envelope, dict) or set(envelope) != {"payload", "kid", "sig"}:
        raise SecurityError("malformed signed envelope")
    kid = envelope["kid"]
    pub = trusted_keys.get(kid)
    if pub is None:
        raise SecurityError(f"unknown or unpinned signing key {kid!r}")
    try:
        Ed25519PublicKey.from_public_bytes(b64u_decode(pub)).verify(
            b64u_decode(envelope["sig"]), canonical_json(envelope["payload"])
        )
    except (InvalidSignature, ValueError) as e:
        raise SecurityError("bad signature") from e
    return envelope["payload"]


# ---------------------------------------------------------------- service auth
# Each caller holds its own random token (secrets/<caller>/service_token).
# Each callee holds only sha256(token) of the callers it accepts (secrets/<callee>/allowed_callers.json).

SERVICE_HEADER = "X-VeriPay-Service"
TOKEN_HEADER = "X-VeriPay-Service-Token"


def new_token() -> str:
    return _secrets.token_urlsafe(32)


def token_hash(token: str) -> str:
    return sha256_hex(token.encode("utf-8"))


def check_service(headers: dict, allowed: dict[str, str], must_be: set[str] | None = None) -> str:
    """allowed = {service_name: sha256(token)}. Returns caller name or raises."""
    name = headers.get(SERVICE_HEADER) or headers.get(SERVICE_HEADER.lower())
    tok = headers.get(TOKEN_HEADER) or headers.get(TOKEN_HEADER.lower())
    if not name or not tok or name not in allowed:
        raise SecurityError("service authentication required")
    if not hmac.compare_digest(allowed[name], token_hash(tok)):
        raise SecurityError("service authentication failed")
    if must_be is not None and name not in must_be:
        raise SecurityError(f"service {name!r} may not call this endpoint")
    return name


# ---------------------------------------------------------------- Flitt signature

def flitt_signature(secret: str, params: dict) -> str:
    """Flitt: SHA-1 of secret + '|' + values of non-empty params sorted by key, joined by '|'.

    'signature' and 'response_signature_string' are excluded.
    """
    vals = []
    for k in sorted(params):
        if k in ("signature", "response_signature_string"):
            continue
        v = params[k]
        if v is None:
            continue
        s = v if isinstance(v, str) else (json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v))
        if s == "":
            continue
        vals.append(s)
    return hashlib.sha1("|".join([secret] + vals).encode("utf-8")).hexdigest()


def flitt_verify(secret: str, params: dict) -> bool:
    sig = params.get("signature")
    if not isinstance(sig, str):
        return False
    return hmac.compare_digest(sig, flitt_signature(secret, params))
