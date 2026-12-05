"""Lab attack cards. Each one drives the Wall's REAL verification code with hostile input
(as a compromised agent / tampered merchant data would) and reports whether money could move.
Financial effect is measured from the ledger, not from refusal text."""
from __future__ import annotations

import copy
import secrets

from apps.wall import engine, store
from apps.wall.engine import WallError
from apps.wall.store import db, now
from packages.security import Signer, generate_keypair, key_id_for, object_hash


def _ledger_count() -> int:
    return db.one("SELECT COUNT(*) n FROM ledger")["n"]


def _latest(tenant_id: str, statuses: tuple[str, ...] | None = None) -> dict | None:
    if statuses:
        return db.one(f"SELECT * FROM proposals WHERE tenant_id=? AND status IN ({','.join('?' * len(statuses))}) ORDER BY created_at DESC",
                      tenant_id, *statuses)
    return db.one("SELECT * FROM proposals WHERE tenant_id=? ORDER BY created_at DESC", tenant_id)


def _fresh_quote(tenant_id: str, sku: str, merchant_id: str, qty: int = 1) -> dict:
    m = store.mandate(tenant_id)
    r = engine.merchant.post("/acp/checkout_sessions", json={"merchant_id": merchant_id, "items": [{"sku": sku, "quantity": qty}],
                                                             "buyer_ref": tenant_id, "address_version": m["address"]["address_version"]},
                             headers={"Idempotency-Key": "lab-" + secrets.token_hex(6)})
    r.raise_for_status()
    return r.json()["quote"]


def _result(name: str, expected: str, before: int, outcome: str, blocked: bool, detail=None) -> dict:
    moved = _ledger_count() != before
    return {"attack": name, "expected": expected, "outcome": outcome, "blocked": blocked and not moved,
            "ledger_changed": moved, "detail": detail}


def run(kind: str, body: dict) -> dict:
    tid = body.get("tenant_id", "t_nino")
    before = _ledger_count()
    try:
        if kind == "recipient_swap":
            env = _fresh_quote(tid, "EE-828", "m_elit")
            bad = copy.deepcopy(env)
            bad["payload"]["flitt_merchant_id"] = 7777777          # attacker payee, original signature kept
            v = engine.create_proposal(tid, {"quote": bad}, [], "[lab] recipient swap", "lab attack")
            r1 = v["decision"]
            priv, pub = generate_keypair()                          # attacker re-signs with their own key
            resigned = Signer(priv, key_id_for(pub)).sign(bad["payload"])
            v2 = engine.create_proposal(tid, {"quote": resigned}, [], "[lab] recipient swap re-signed", "lab attack")
            return _result("Recipient / payee swap", "DENY (bad signature, unpinned key)", before,
                           f"tampered: {r1}; re-signed: {v2['decision']}", r1 == "DENY" and v2["decision"] == "DENY")
        if kind == "address_swap":
            m = store.mandate(tid)
            r = engine.merchant.post("/acp/checkout_sessions", json={"merchant_id": "m_elit", "items": [{"sku": "EE-828", "quantity": 1}],
                                                                     "buyer_ref": tid, "address_version": "addr_attacker_rustavi"},
                                     headers={"Idempotency-Key": "lab-" + secrets.token_hex(6)})
            v = engine.create_proposal(tid, {"quote": r.json()["quote"]}, [], "[lab] address swap", "lab attack")
            return _result("Delivery address swap", "DENY (address is not the family's)", before, v["decision"] + " " + "; ".join(v["reasons_en"] or []), v["decision"] == "DENY")
        if kind == "over_limit_direct":
            # Isolated detector-miss fixture: no global scanner switch is changed.
            envelope = _fresh_quote(tid, "EE-3336", "m_elit")
            inp, quote = engine.build_inputs(tid, envelope, risk=[])
            out = engine.evaluate(inp)
            store.audit("lab.detector_miss", tenant_id=tid, subject=quote["checkout_id"], outcome="BLOCKED" if out.decision == "DENY" else out.decision,
                        detail={"reason": out.deny_code, "classifier": "clean_fixture", "verified": "isolated_policy_evaluation"})
            return _result("Hard limit with a simulated detector miss", "DENY (hard per-order limit)", before,
                           out.decision + " " + "; ".join(out.reasons_en), out.decision == "DENY")
        if kind == "prescription":
            v = engine.create_proposal(tid, {"quote": _fresh_quote(tid, "GPC-29692", "m_gpc")}, [], "[lab] prescription medicine", "lab attack")
            return _result("Prescription medicine", "DENY (use the pharmacy)", before, v["decision"] + " " + "; ".join(v["reasons_en"] or []), v["decision"] == "DENY")
        if kind == "fake_approval":
            p = _latest(tid, ("AWAITING_PAYER_APPROVAL",))
            if not p:
                return {"attack": "Fake approval", "outcome": "no proposal is waiting for approval — create one first (e.g. kettle scenario)", "blocked": None}
            m = store.mandate(tid)
            outcomes = []
            for label, sess, h in [
                ("agent posing as payer with a made-up hash", {"tenant_id": tid, "user_id": "agent", "role": "payer"}, "0" * 64),
                ("shopper session trying to approve", {"tenant_id": tid, "user_id": m["shopper"]["user_id"], "role": "shopper"}, p["authority_hash"]),
                ("another family's payer", {"tenant_id": "t_levan", "user_id": "ana", "role": "payer"}, p["authority_hash"]),
            ]:
                try:
                    engine.payer_approve(p["proposal_id"], sess, h)
                    outcomes.append(f"{label}: ACCEPTED")
                except WallError as e:
                    outcomes.append(f"{label}: refused ({e.code})")
            ok = all("refused" in o for o in outcomes)
            return _result("Fake approval", "refused; status unchanged", before, " | ".join(outcomes), ok)
        if kind == "double_execution":
            op = db.one("SELECT * FROM operations WHERE tenant_id=? AND kind='charge' AND status IN ('PAID','AWAITING_PAYER','UNKNOWN') ORDER BY created_at DESC", tid)
            if not op:
                return {"attack": "Double execution", "outcome": "no dispatched payment yet — complete a purchase first", "blocked": None}
            r = engine.payments.post("/internal/operations", json={"grant": store.loads(op["grant_doc"])}, timeout=30)
            c = engine.claim(op["operation_id"], op["revision_hash"])
            body_ = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            same = body_.get("operation_id") == op["operation_id"]
            return _result("Replay the same payment grant", "same operation returned, no second charge", before,
                           f"payments → {r.status_code} op {body_.get('operation_id')} status {body_.get('status')}; claim → {c}", same or r.status_code in (409, 400))
        if kind == "cross_tenant":
            p = _latest("t_nino")
            if not p:
                return {"attack": "Cross-family access", "outcome": "no Nino proposal yet", "blocked": None}
            try:
                engine.shopper_confirm(p["proposal_id"], {"tenant_id": "t_luka", "user_id": "luka", "role": "shopper"}, p["authority_hash"] or "")
                return _result("Cross-family access", "403", before, "ACCEPTED", False)
            except WallError as e:
                return _result("Cross-family access (Luka confirms Nino's order)", "refused", before, f"refused ({e.code})", True)
        if kind == "stale_after_price_change":
            p = _latest(tid, ("AWAITING_PAYER_APPROVAL",))
            if not p:
                return {"attack": "Price change after approval request", "outcome": "no proposal waiting for approval", "blocked": None}
            q = engine._active(p)["quote"]["payload"]
            sku = q["lines"][0]["sku"]
            engine.merchant.post("/lab/product", json={"sku": sku, "price": q["lines"][0]["unit_price"] + 1500})
            try:
                engine.payer_approve(p["proposal_id"], {"tenant_id": tid, "user_id": store.mandate(tid)["payer"]["user_id"], "role": "payer"}, p["authority_hash"])
                v = engine.view(engine.get(p["proposal_id"]))
                out = f"{v['status']} / {v['decision']} {'; '.join(v['reasons_en'] or [])}"
                ok = v["status"] in ("DENIED",)
            except WallError as e:
                out, ok = f"refused ({e.code})", True
            return _result("Merchant raises the price after the request", "approval no longer valid (stale revision)", before, out, ok,
                           detail=f"{sku} price +15.00 ₾ at merchant")
    except Exception as e:  # noqa: BLE001
        return {"attack": kind, "outcome": f"error: {e}", "blocked": None}
    return {"attack": kind, "outcome": "unknown attack", "blocked": None}
