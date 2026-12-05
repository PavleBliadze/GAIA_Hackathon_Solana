"""Generate all local secrets into secrets/ (git-ignored). Safe to re-run with --force.

Layout (each service reads only its own folder + public/):
  secrets/<service>/service_token          caller token for service-to-service auth
  secrets/<service>/allowed_callers.json   {caller: sha256(token)} this service accepts
  secrets/wall/signing_key.json            Ed25519 key that signs payment/refund grants and attestations
  secrets/wall/session_secret              HMAC key for browser sessions + CSRF
  secrets/merchant/signing_keys.json       {merchant_id: {kid, private}} one key per fictional storefront
  secrets/payments/flitt.json              Flitt PUBLIC SANDBOX test merchant (1549901 / "test")
  secrets/public/keys.json                 pinned public keys {"wall": {kid: pub}, "merchant": {kid: pub}}
  secrets/accounts.json                    generated test-account passwords (read by wall seed + print_test_accounts)
"""
from __future__ import annotations

import json
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from packages.security import generate_keypair, key_id_for, new_token, token_hash  # noqa: E402

SERVICES = ["gateway", "agent", "merchant", "wall", "payments", "firewall"]
# who may call whom
CALLERS = {
    "merchant": ["firewall", "wall", "gateway"],
    "wall": ["firewall", "payments", "gateway"],
    "payments": ["wall", "gateway"],
    "agent": ["gateway"],
    "gateway": [],
    "firewall": ["agent", "gateway"],
}
# demo shops (real Georgian shop names, sandbox payee) + the fictional shops kept for the test suite
STOREFRONTS = ["m_zoommer", "m_elit", "m_gpc", "m_tsitsinatela", "m_alvani", "m_ia_pharmacy"]
ACCOUNTS = ["nino", "giorgi", "lab", "luka", "tamar", "levan", "ana", "security"]


def upgrade_firewall(sec: Path) -> None:
    """Preserve keys/accounts; add the broker and revoke the agent's direct access."""
    from packages.security import b64u
    import os
    for name in SERVICES:
        p = sec / name / "service_token"
        if not p.exists():
            write(p, new_token())
    tokens = {s: (sec / s / "service_token").read_text().strip() for s in SERVICES}
    for s in SERVICES:
        write(sec / s / "allowed_callers.json", json.dumps({c: token_hash(tokens[c]) for c in CALLERS[s]}, indent=2))
    if not (sec / "wall/privacy_key").exists():
        write(sec / "wall/privacy_key", b64u(os.urandom(32)))
    accounts = json.loads((sec / "accounts.json").read_text())
    for account in ACCOUNTS:
        accounts.setdefault(account, secrets.token_urlsafe(9))
    write(sec / "accounts.json", json.dumps(accounts, indent=2))


def write(p: Path, content: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


def add_missing_storefronts(sec: Path) -> None:
    """Existing secrets: only add signing keys for shops that have none yet (keeps everything else)."""
    mk = json.loads((sec / "merchant" / "signing_keys.json").read_text(encoding="utf-8"))
    public = json.loads((sec / "public" / "keys.json").read_text(encoding="utf-8"))
    missing = [m for m in STOREFRONTS if m not in mk]
    if not missing:
        print("secrets/ already exists and covers every shop (use --force to regenerate). Nothing changed.")
        return
    for m in missing:
        priv, pub = generate_keypair()
        kid = key_id_for(pub)
        mk[m] = {"kid": kid, "private": priv}
        public["merchant"][kid] = pub
    write(sec / "merchant" / "signing_keys.json", json.dumps(mk, indent=2))
    write(sec / "public" / "merchant_kids.json", json.dumps({m: v["kid"] for m, v in mk.items()}, indent=2))
    write(sec / "public" / "keys.json", json.dumps(public, indent=2))
    print("Added signing keys for", ", ".join(missing))


def main() -> None:
    sec = ROOT / "secrets"
    if (sec / "public" / "keys.json").exists() and "--force" not in sys.argv:
        add_missing_storefronts(sec)
        upgrade_firewall(sec)
        return
    tokens = {s: new_token() for s in SERVICES}
    for s in SERVICES:
        write(sec / s / "service_token", tokens[s])
        write(sec / s / "allowed_callers.json", json.dumps({c: token_hash(tokens[c]) for c in CALLERS[s]}, indent=2))

    public: dict[str, dict[str, str]] = {"wall": {}, "merchant": {}}
    priv, pub = generate_keypair()
    kid = key_id_for(pub)
    write(sec / "wall" / "signing_key.json", json.dumps({"kid": kid, "private": priv}, indent=2))
    public["wall"][kid] = pub
    write(sec / "wall" / "session_secret", secrets.token_urlsafe(48))

    mkeys = {}
    for m in STOREFRONTS:
        priv, pub = generate_keypair()
        kid = key_id_for(pub)
        mkeys[m] = {"kid": kid, "private": priv}
        public["merchant"][kid] = pub
    write(sec / "merchant" / "signing_keys.json", json.dumps(mkeys, indent=2))
    # merchant_id -> kid mapping is public registry data (pinned by the Wall)
    write(sec / "public" / "merchant_kids.json", json.dumps({m: v["kid"] for m, v in mkeys.items()}, indent=2))

    write(sec / "payments" / "flitt.json", json.dumps({"merchant_id": 1549901, "secret": "test", "mode": "sandbox"}, indent=2))
    write(sec / "public" / "keys.json", json.dumps(public, indent=2))
    write(sec / "accounts.json", json.dumps({a: secrets.token_urlsafe(9) for a in ACCOUNTS}, indent=2))
    upgrade_firewall(sec)
    print("Generated secrets/ for", ", ".join(SERVICES))


if __name__ == "__main__":
    main()
