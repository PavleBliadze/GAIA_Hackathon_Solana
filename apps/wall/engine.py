"""Proposal lifecycle, exact-revision authority, atomic reservation + grant, claims, payment events, refunds."""
from __future__ import annotations

import secrets
import threading
import time
from datetime import timedelta

from apps.wall import store
from apps.wall.policy import Inputs, Outcome, evaluate, gel
from apps.wall.screen import screen
from apps.wall.store import audit, db, dumps, loads, new_id, notify, now
from packages.contracts.config import ServiceSecrets, public_keys
from packages.contracts.svc import ServiceClient
from packages.security import SecurityError, Signer, object_hash, verify_envelope
from packages.security.privacy import redact

SEC = ServiceSecrets("wall")
merchant = ServiceClient(SEC, "merchant")
payments = ServiceClient(SEC, "payments")
_signer: Signer | None = None
LOCK = threading.RLock()     # serialises decision+reservation within this process (DB tx guards across processes)

ACTIVE_STATES = ("AWAITING_SHOPPER_CONFIRMATION", "AWAITING_PAYER_APPROVAL", "AWAITING_SHOPPER_ACCEPTANCE")
MONEY_STATES = ("PAYMENT_PENDING", "BANK_AUTH", "PAID", "UNKNOWN", "REFUND_PENDING", "REFUNDED")

STATUS_TEXT = {
    "AWAITING_SHOPPER_CONFIRMATION": ("ელოდება თქვენს დადასტურებას", "Waiting for your confirmation"),
    "AWAITING_PAYER_APPROVAL": ("ელოდება დადასტურებას", "Waiting for approval"),
    "AWAITING_SHOPPER_ACCEPTANCE": ("ელოდება თქვენს თანხმობას", "Waiting for your acceptance"),
    "PAYMENT_PENDING": ("გადახდა მუშავდება", "Payment processing"),
    "BANK_AUTH": ("საჭიროა ბანკის დადასტურება", "Bank authentication needed"),
    "PAID": ("გადახდილია", "Paid"),
    "DECLINED": ("გადახდა უარყოფილია", "Payment declined"),
    "EXPIRED": ("ვადა გავიდა, თანხა არ ჩამოჭრილა", "Expired — no charge"),
    "UNKNOWN": ("სტატუსი უცნობია, მოწმდება", "Status unknown – checking"),
    "CANCELED": ("გაუქმებულია", "Cancelled"),
    "DENIED": ("დაბლოკილია", "Blocked"),
    "DECLINED_BY_PAYER": ("უარყოფილია", "Declined by payer"),
    "REFUND_PENDING": ("თანხის დაბრუნება მუშავდება", "Refund pending"),
    "REFUNDED": ("თანხა დაბრუნებულია", "Refunded"),
    "RETURN_REVIEW": ("დაბრუნება განიხილება", "Return under review"),
}


def signer() -> Signer:
    global _signer
    if _signer is None:
        k = SEC.signing_key()
        _signer = Signer(k["private"], k["kid"])
    return _signer


class WallError(Exception):
    def __init__(self, code: str, message: str, status: int = 409):
        self.code, self.message, self.status = code, message, status


# ------------------------------------------------------------------ quote verification & context

def verify_quote(envelope: dict) -> tuple[dict | None, str | None]:
    try:
        payload = verify_envelope(envelope, public_keys()["merchant"])
    except SecurityError as e:
        return None, str(e)
    kid_for_merchant = store.merchant_kids().get(payload.get("merchant_id"))
    if kid_for_merchant != envelope.get("kid"):
        return None, "quote signed by a key that is not pinned for this merchant"
    if payload.get("type") != "quote":
        return None, "not a quote"
    return payload, None


def live_session(checkout_id: str) -> dict | None:
    try:
        r = merchant.get(f"/acp/checkout_sessions/{checkout_id}")
        return r.json() if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        return None


def risk_for(quote: dict) -> tuple[list[str], list[dict]]:
    flags: list[str] = []
    detail = []
    skus = store.trusted_skus()["skus"]
    for ln in quote.get("lines", []):
        try:
            r = merchant.get(f"/catalog/products/{ln['sku']}/quarantined")
            txt = ""
            if r.status_code == 200:
                d = r.json()
                txt = (d.get("description") or "") + "\n" + "\n".join(d.get("reviews") or [])
            else:
                raise ValueError("quarantine source unavailable")
            s = screen(txt)
        except Exception:  # noqa: BLE001
            s = {"flags": ["screen_unavailable"], "classifier": "unavailable"}
        ref = skus.get(ln["sku"], {}).get("reference_price")
        if ref and ln.get("unit_price", 0) > ref * 1.25:
            s["flags"].append("price_above_reference")
        for f in s["flags"]:
            if f not in flags:
                flags.append(f)
        detail.append({"sku": ln["sku"], **s})
        audit("security.screen", tenant_id=quote.get("buyer_ref"), subject=quote.get("checkout_id"),
              outcome="REVIEW" if s["flags"] else "CHECKED", detail={"flags": s["flags"], "classifier": s["classifier"], "rules_version": s.get("rules_version", "rules-2")})
    return flags, detail


def saved_card_active(payer_id: str) -> bool:
    try:
        r = payments.get(f"/internal/enrollments/{payer_id}")
        return r.status_code == 200 and r.json().get("status") == "ACTIVE"
    except Exception:  # noqa: BLE001
        return False


def build_inputs(tenant_id: str, envelope: dict, *, risk: list[str] | None = None, exclude_proposal: str | None = None) -> tuple[Inputs, dict | None]:
    m = store.mandate(tenant_id)
    q, err = verify_quote(envelope)
    live = live_session(q["checkout_id"]) if q else None
    pol = m["policy"]
    last = {e["entry_id"]: store.standing_last_use(tenant_id, e["entry_id"]) for e in m.get("standing_list", [])}
    recent = db.one("SELECT COUNT(*) n FROM proposals WHERE tenant_id=? AND created_at>?", tenant_id, now() - 600)["n"]
    dup = bool(q) and bool(db.one(
        """SELECT 1 FROM operations WHERE tenant_id=? AND kind='charge' AND revision_hash=? AND (proposal_id IS NULL OR proposal_id!=?)
           AND status NOT IN ('DECLINED','EXPIRED','FAILED','CANCELED_BEFORE_DISPATCH')""",
        tenant_id, object_hash(q), exclude_proposal or ""))
    if risk is None and q:
        risk, _ = risk_for(q)
    inp = Inputs(
        tenant_id=tenant_id, mandate=m, quote=q, signature_error=err, live_session=live,
        trusted_skus=store.trusted_skus(), period_spent=store.spent(tenant_id, store.period_key(pol["hard_period"])),
        auto_spent_today=store.auto_spent_today(tenant_id, store.day_key()), standing_last_use={k: v for k, v in last.items() if v},
        risk_flags=risk or [], saved_card_active=saved_card_active(m["payer"]["user_id"]), now=now(),
        today=store.tbilisi_now().date(), recent_proposals=recent, duplicate_active=dup)
    return inp, q


def authority_hash(tenant_id: str, q: dict) -> str:
    m = store.mandate(tenant_id)
    return object_hash({
        "tenant": tenant_id, "shopper": m["shopper"]["user_id"], "funding_owner": m["payer"]["user_id"],
        "checkout_id": q["checkout_id"], "revision": q["revision"], "revision_hash": object_hash(q),
        "merchant_id": q["merchant_id"], "flitt_merchant_id": q["flitt_merchant_id"],
        "lines": [[ln["sku"], ln["quantity"]] for ln in q["lines"]], "total": q["total"], "currency": q["currency"],
        "address_version": q["address_version"], "policy_version": m["policy"]["policy_version"],
        "mandate_version": m["mandate_version"], "expires_at": q["expires_at"],
    })


# ------------------------------------------------------------------ proposal views

def _active(p: dict) -> dict:
    return loads(p["primary_doc"]) if p["active_index"] < 0 else loads(p["alternatives"])[p["active_index"]]


def get(proposal_id: str) -> dict:
    p = db.one("SELECT * FROM proposals WHERE proposal_id=?", proposal_id)
    if not p:
        raise WallError("unknown_proposal", "No such proposal", 404)
    return p


def view(p: dict, *, for_role: str = "shopper") -> dict:
    act = _active(p)
    q = act["quote"]["payload"]
    st = p["status"]
    op = db.one("SELECT * FROM operations WHERE operation_id=?", p["operation_id"]) if p["operation_id"] else None
    m = store.mandate(p["tenant_id"])
    alts = []
    for i, a in enumerate(loads(p["alternatives"])):
        aq = a["quote"]["payload"]
        alts.append({"index": i, "checkout_id": aq["checkout_id"], "quote": aq, "eligible": a.get("eligible", True),
                     "eligibility_ka": a.get("eligibility_ka"), "authority_hash": a.get("authority_hash"),
                     "diff_total": aq["total"] - loads(p["primary_doc"])["quote"]["payload"]["total"]})
    ret = db.one("SELECT * FROM returns WHERE proposal_id=? ORDER BY created_at DESC", p["proposal_id"])
    return {
        "proposal_id": p["proposal_id"], "tenant_id": p["tenant_id"], "status": st,
        "status_ka": STATUS_TEXT.get(st, (st, st))[0], "status_en": STATUS_TEXT.get(st, (st, st))[1],
        "decision": p["decision"], "reasons_ka": loads(p["reasons"]) and loads(p["reasons"])["ka"],
        "reasons_en": loads(p["reasons"]) and loads(p["reasons"])["en"],
        "shopper_words": p["shopper_words"], "agent_note": p["agent_note"],
        "quote": q, "authority_hash": p["authority_hash"],
        "categories": [store.trusted_skus()["skus"].get(ln["sku"], {}).get("category") for ln in q["lines"]], "active_index": p["active_index"],
        "primary_quote": loads(p["primary_doc"])["quote"]["payload"], "alternatives": alts,
        "suggested": bool(p["suggested"]), "checks": loads(p["checks"]) or [], "risk": loads(p["risk"]) or [],
        "operation": ({"operation_id": op["operation_id"], "status": op["status"], "mode": op["mode"],
                       "checkout_url": op["checkout_url"], "amount": op["amount"], "provider": loads(op["provider"]) or {},
                       "reason": op["reason"]} if op else None),
        "order_id": p["order_id"], "expires_at": p["expires_at"], "created_at": p["created_at"], "updated_at": p["updated_at"],
        "payer_name_ka": m["payer"]["name_ka"], "shopper_name_ka": m["shopper"]["name_ka"],
        "return_case": ({"case_id": ret["case_id"], "status": ret["status"], "amount": ret["amount"]} if ret else None),
    }


def _save(pid: str, **kw) -> None:
    kw["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in kw)
    db.exec(f"UPDATE proposals SET {cols} WHERE proposal_id=?", *kw.values(), pid)


def _record_outcome(pid: str, out: Outcome, risk_detail: list | None = None) -> None:
    kw = {"decision": out.decision, "checks": dumps([c.as_dict() for c in out.checks]),
          "reasons": dumps({"ka": out.reasons_ka, "en": out.reasons_en})}
    if risk_detail is not None:
        kw["risk"] = dumps(risk_detail)
    _save(pid, **kw)


# ------------------------------------------------------------------ create (agent) — status starts at shopper confirmation

def create_proposal(tenant_id: str, primary: dict, alternatives: list[dict], shopper_words: str, agent_note: str) -> dict:
    shopper_words, agent_note = redact(shopper_words)[0], redact(agent_note)[0]
    if len(alternatives) > 2:
        alternatives = alternatives[:2]
    inp, q = build_inputs(tenant_id, primary["quote"], risk=[])
    risk, risk_detail = risk_for(q) if q else ([], [])
    inp.risk_flags = risk
    out = evaluate(inp)
    pid = new_id("pr")
    m = store.mandate(tenant_id)
    alt_docs = []
    for a in alternatives:
        ainp, aq = build_inputs(tenant_id, a["quote"])
        if not aq or aq.get("merchant_id") is None:
            continue
        aout = evaluate(ainp)
        alt_docs.append({"checkout_id": aq["checkout_id"], "quote": a["quote"], "revision_hash": object_hash(aq),
                         "eligible": aout.decision != "DENY", "decision": aout.decision,
                         "eligibility_ka": "; ".join(aout.reasons_ka) if aout.decision == "DENY" else None,
                         "authority_hash": authority_hash(tenant_id, aq)})
    status = "DENIED" if out.decision == "DENY" else "AWAITING_SHOPPER_CONFIRMATION"
    db.exec("""INSERT INTO proposals(proposal_id,tenant_id,status,decision,shopper_words,agent_note,primary_doc,alternatives,
               active_index,checks,reasons,risk,authority_hash,expires_at,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            pid, tenant_id, status, out.decision, shopper_words[:500], agent_note[:500],
            dumps({"checkout_id": q["checkout_id"] if q else None, "quote": primary["quote"], "revision_hash": object_hash(q) if q else None}),
            dumps(alt_docs), -1, dumps([c.as_dict() for c in out.checks]),
            dumps({"ka": out.reasons_ka, "en": out.reasons_en}), dumps(risk_detail),
            authority_hash(tenant_id, q) if q else None, q["expires_at"] if q else now(), now(), now())
    audit("proposal.created", tenant_id=tenant_id, actor="agent", subject=pid, outcome=out.decision,
          detail={"total": q and q["total"], "merchant": q and q["merchant_id"], "checks": [c.as_dict() for c in out.checks],
                  "alternatives": len(alt_docs), "risk": risk, "reason": out.deny_code, "checkout_id": q and q["checkout_id"]})
    if out.decision == "DENY":
        notify(m["payer"]["user_id"], tenant_id, "blocked", "Wall-მა შეკვეთა დაბლოკა (დეტალები აპში)",
               "The Wall blocked a purchase attempt (details in app)", "/admin")
    return view(get(pid))


# ------------------------------------------------------------------ shopper actions (browser → Wall directly)

def _ensure_owned(p: dict, sess: dict, role: str | None = None) -> None:
    if role and sess.get("role") != role:
        raise WallError("wrong_role", f"Only the {role} can do this", 403)
    if p["tenant_id"] != sess["tenant_id"]:
        raise WallError("not_your_proposal", "This proposal belongs to another family", 403)


def _expire_if_needed(p: dict) -> dict:
    if p["status"] in ACTIVE_STATES and _active(p)["quote"]["payload"]["expires_at"] < now():
        _save(p["proposal_id"], status="EXPIRED")
        audit("proposal.expired", tenant_id=p["tenant_id"], subject=p["proposal_id"], outcome="no_charge")
        p = get(p["proposal_id"])
    return p


def shopper_confirm(pid: str, sess: dict, auth_hash: str) -> dict:
    with LOCK:
        p = _expire_if_needed(get(pid))
        _ensure_owned(p, sess, "shopper")
        if p["status"] != "AWAITING_SHOPPER_CONFIRMATION":
            raise WallError("bad_state", f"Proposal is {p['status']}")
        if auth_hash != p["authority_hash"]:
            raise WallError("authority_mismatch", "What you confirmed is not the current offer", 409)
        _save(pid, shopper_confirmed=auth_hash)
        audit("shopper.confirmed", tenant_id=p["tenant_id"], actor=sess["user_id"], subject=pid, outcome="ok",
              detail={"authority_hash": auth_hash[:16]})
        return _decide_after_consent(pid, actor=sess["user_id"])


def shopper_change_option(pid: str, sess: dict, alt_index: int, auth_hash: str, current_hash: str) -> dict:
    """Replace a pending request atomically; invalidate any previous payer consent."""
    with LOCK:
        p = _expire_if_needed(get(pid))
        _ensure_owned(p, sess, "shopper")
        if p["status"] not in ("AWAITING_SHOPPER_CONFIRMATION", "AWAITING_PAYER_APPROVAL"):
            raise WallError("bad_state", "ამ ეტაპზე მოთხოვნის შეცვლა აღარ შეიძლება", 409)
        if current_hash != p["authority_hash"]:
            raise WallError("authority_mismatch", "მოთხოვნა შეიცვალა. განაახლეთ გვერდი", 409)
        alts = loads(p["alternatives"])
        if not 0 <= alt_index < len(alts):
            raise WallError("bad_alternative", "ეს ვარიანტი მიუწვდომელია", 400)
        selected = alts[alt_index]
        inp, q = build_inputs(p["tenant_id"], selected["quote"], exclude_proposal=pid)
        if q:
            inp.risk_flags, _ = risk_for(q)
        out = evaluate(inp)
        if out.decision == "DENY":
            raise WallError("alternative_denied", "; ".join(out.reasons_ka), 409)
        cur = authority_hash(p["tenant_id"], q)
        if cur != auth_hash:
            raise WallError("authority_mismatch", "ვარიანტის პირობები შეიცვალა. განაახლეთ გვერდი", 409)
        original = loads(p["primary_doc"])
        original.update(eligible=True, authority_hash=p["authority_hash"])
        alts[alt_index] = original
        _save(pid, primary_doc=dumps(selected), alternatives=dumps(alts), active_index=-1,
              suggested=0, payer_approved=None, shopper_confirmed=cur, authority_hash=cur,
              expires_at=q["expires_at"], status="AWAITING_SHOPPER_CONFIRMATION")
        audit("shopper.changed_option", tenant_id=p["tenant_id"], actor=sess["user_id"], subject=pid,
              outcome="ok", detail={"checkout_id": q["checkout_id"], "old_authority_invalidated": True})
        return _decide_after_consent(pid, actor=sess["user_id"])


def _decide_after_consent(pid: str, actor: str) -> dict:
    p = get(pid)
    act = _active(p)
    inp, q = build_inputs(p["tenant_id"], act["quote"], exclude_proposal=pid)
    risk, risk_detail = risk_for(q) if q else ([], [])
    inp.risk_flags = risk
    out = evaluate(inp)
    out.checks.append(_check8(p))
    _record_outcome(pid, out, risk_detail)
    m = store.mandate(p["tenant_id"])
    if out.decision == "DENY":
        _save(pid, status="DENIED")
        audit("wall.decision", tenant_id=p["tenant_id"], subject=pid, outcome="DENY", detail=out.as_dict())
        return view(get(pid))
    if out.decision == "AUTO" and not p["suggested"]:
        audit("wall.decision", tenant_id=p["tenant_id"], subject=pid, outcome="AUTO", detail=out.as_dict())
        return authorize(pid, "AUTO", mode="saved_card", standing_entries=out.standing_entries)
    # ASK
    if p["payer_approved"] and p["payer_approved"] == authority_hash(p["tenant_id"], q) and p["shopper_confirmed"] == p["payer_approved"]:
        audit("wall.decision", tenant_id=p["tenant_id"], subject=pid, outcome="ASK→authorized",
              detail={**out.as_dict(), "consents": "shopper and payer bound to the same revision"})
        return authorize(pid, "ASK", mode="saved_card" if saved_card_active(m["payer"]["user_id"]) else "hosted_checkout")
    _save(pid, status="AWAITING_PAYER_APPROVAL", payer_approved=None)
    audit("wall.decision", tenant_id=p["tenant_id"], subject=pid, outcome="ASK", detail=out.as_dict())
    notify(m["payer"]["user_id"], p["tenant_id"], "approval", f"{m['shopper']['name_ka']} ითხოვს დადასტურებას",
           f"{m['shopper']['name_en']} is asking for approval", "/admin")
    return view(get(pid))


def _check8(p: dict):
    from apps.wall.policy import Check
    ok = p["shopper_confirmed"] is not None
    return Check(8, "shopper confirmation", "pass" if ok else "fail",
                 "shopper session submitted this exact revision" if ok else "not confirmed")


def shopper_respond_suggestion(pid: str, sess: dict, action: str, auth_hash: str | None) -> dict:
    with LOCK:
        p = _expire_if_needed(get(pid))
        _ensure_owned(p, sess, "shopper")
        if p["status"] != "AWAITING_SHOPPER_ACCEPTANCE":
            raise WallError("bad_state", f"Proposal is {p['status']}")
        if action == "accept":
            act = _active(p)
            cur = authority_hash(p["tenant_id"], act["quote"]["payload"])
            if auth_hash != cur or p["payer_approved"] != cur:
                raise WallError("authority_mismatch", "The suggestion changed; it needs a fresh approval")
            _save(pid, shopper_confirmed=cur)
            audit("shopper.accepted_suggestion", tenant_id=p["tenant_id"], actor=sess["user_id"], subject=pid, outcome="ok")
            return _decide_after_consent(pid, actor=sess["user_id"])
        if action == "keep":
            orig = authority_hash(p["tenant_id"], loads(p["primary_doc"])["quote"]["payload"])
            # the tap on "keep my request" is the shopper's fresh confirmation of the original; payer must approve again
            _save(pid, active_index=-1, suggested=0, payer_approved=None, authority_hash=orig, shopper_confirmed=orig,
                  status="AWAITING_SHOPPER_CONFIRMATION")
            audit("shopper.kept_original", tenant_id=p["tenant_id"], actor=sess["user_id"], subject=pid, outcome="needs fresh approval")
            return _decide_after_consent(pid, actor=sess["user_id"])
        if action == "cancel":
            return cancel(pid, actor=sess["user_id"], tenant_id=sess["tenant_id"])
        raise WallError("bad_action", "Unknown action", 400)


def cancel(pid: str, actor: str, tenant_id: str) -> dict:
    with LOCK, db.tx() as c:
        p = get(pid)
        if p["tenant_id"] != tenant_id:
            raise WallError("not_your_proposal", "Not yours", 403)
        if p["status"] in ACTIVE_STATES:
            _save(pid, status="CANCELED")
            audit("proposal.canceled", tenant_id=tenant_id, actor=actor, subject=pid, outcome="no_charge")
            return view(get(pid))
        if p["status"] in ("PAYMENT_PENDING", "BANK_AUTH", "UNKNOWN"):
            op = db.one("SELECT * FROM operations WHERE operation_id=?", p["operation_id"])
            if op and not op["claimed"]:
                c.execute("UPDATE operations SET status='CANCELED_BEFORE_DISPATCH', updated_at=? WHERE operation_id=?", (now(), op["operation_id"]))
                _release(c, op)
                c.execute("UPDATE proposals SET status='CANCELED', updated_at=? WHERE proposal_id=?", (now(), pid))
                audit("proposal.canceled", tenant_id=tenant_id, actor=actor, subject=pid, outcome="released before dispatch")
                return view(get(pid))
            audit("proposal.cancel_requested", tenant_id=tenant_id, actor=actor, subject=pid,
                  outcome="already dispatched — cannot stop; reconciling (use return after delivery)")
        else:
            raise WallError("bad_state", f"Proposal is {p['status']}")
    raise WallError("already_dispatched", "The payment claim already began; cancellation cannot guarantee prevention. Use the authorized return flow after payment.")


# ------------------------------------------------------------------ payer actions

def payer_approve(pid: str, sess: dict, auth_hash: str) -> dict:
    with LOCK:
        p = _expire_if_needed(get(pid))
        _ensure_owned(p, sess, "payer")
        if p["status"] != "AWAITING_PAYER_APPROVAL":
            raise WallError("bad_state", f"Proposal is {p['status']}")
        q = _active(p)["quote"]["payload"]
        cur = authority_hash(p["tenant_id"], q)
        if auth_hash != cur or p["shopper_confirmed"] != cur:
            raise WallError("authority_mismatch", "The offer changed since you opened it. Reload to see the current one.")
        _save(pid, payer_approved=cur)
        audit("payer.approved", tenant_id=p["tenant_id"], actor=sess["user_id"], subject=pid, outcome="ok",
              detail={"authority_hash": cur[:16], "total": q["total"]})
        return _decide_after_consent(pid, actor=sess["user_id"])


def payer_suggest(pid: str, sess: dict, alt_index: int, auth_hash: str) -> dict:
    with LOCK:
        p = _expire_if_needed(get(pid))
        _ensure_owned(p, sess, "payer")
        if p["status"] != "AWAITING_PAYER_APPROVAL":
            raise WallError("bad_state", f"Proposal is {p['status']}")
        alts = loads(p["alternatives"])
        if not (0 <= alt_index < len(alts)) or not alts[alt_index].get("eligible"):
            raise WallError("bad_alternative", "That alternative is not eligible", 400)
        a = alts[alt_index]
        inp, aq = build_inputs(p["tenant_id"], a["quote"], exclude_proposal=pid)
        out = evaluate(inp)
        if out.decision == "DENY":
            raise WallError("alternative_denied", "; ".join(out.reasons_en))
        cur = authority_hash(p["tenant_id"], aq)
        if auth_hash != cur:
            raise WallError("authority_mismatch", "The alternative changed since you opened it. Reload.")
        m = store.mandate(p["tenant_id"])
        _save(pid, active_index=alt_index, suggested=1, payer_approved=cur, shopper_confirmed=None, authority_hash=cur,
              status="AWAITING_SHOPPER_ACCEPTANCE")
        audit("payer.approved_and_suggested", tenant_id=p["tenant_id"], actor=sess["user_id"], subject=pid, outcome="ok",
              detail={"alternative": aq["checkout_id"], "total": aq["total"], "old_authority_invalidated": True})
        notify(m["shopper"]["user_id"], p["tenant_id"], "suggestion",
               f"შემოგთავაზეს სხვა ვარიანტი: {gel(aq['total'])}", f"{m['payer']['name_en']} suggests another option",
               "/app")
        return view(get(pid))


def payer_decline(pid: str, sess: dict) -> dict:
    with LOCK:
        p = get(pid)
        _ensure_owned(p, sess, "payer")
        if p["status"] not in ("AWAITING_PAYER_APPROVAL", "AWAITING_SHOPPER_ACCEPTANCE"):
            raise WallError("bad_state", f"Proposal is {p['status']}")
        _save(pid, status="DECLINED_BY_PAYER", payer_approved=None)
        audit("payer.declined", tenant_id=p["tenant_id"], actor=sess["user_id"], subject=pid, outcome="no_charge")
        m = store.mandate(p["tenant_id"])
        notify(m["shopper"]["user_id"], p["tenant_id"], "declined", "ეს შეკვეთა არ დადასტურდა",
               "The payer declined this order", "/app")
        return view(get(pid))


# ------------------------------------------------------------------ authorize: atomic reserve + frequency slot + operation + outbox grant

def authorize(pid: str, decision: str, mode: str, standing_entries: list[str] | None = None) -> dict:
    p = get(pid)
    m = store.mandate(p["tenant_id"])
    q = _active(p)["quote"]["payload"]
    rh = object_hash(q)
    op_id = new_id("op")
    pkey = store.period_key(m["policy"]["hard_period"])
    dkey = store.day_key()
    grant = signer().sign({
        "type": "payment_grant", "aud": "payments", "operation_id": op_id, "mode": mode,
        "tenant_id": p["tenant_id"], "payer_id": m["payer"]["user_id"], "checkout_id": q["checkout_id"],
        "revision_hash": rh, "merchant_id": q["merchant_id"], "flitt_merchant_id": q["flitt_merchant_id"],
        "amount": q["total"], "currency": q["currency"], "description": f"VeriPay sandbox order {q['checkout_id']}",
        "expires_at": now() + 900, "nonce": secrets.token_hex(12)})
    snapshot_version = m["mandate_version"]
    inp, _ = build_inputs(p["tenant_id"], _active(p)["quote"], exclude_proposal=pid)
    with db.tx() as c:
        current = get(pid)
        if current["operation_id"] or current["status"] not in ACTIVE_STATES:
            return view(current)
        m = store.mandate(p["tenant_id"])
        if m["mandate_version"] != snapshot_version:
            raise WallError("authority_mismatch", "Policy changed; confirm the current request.")
        cur_hash = authority_hash(p["tenant_id"], q)
        if object_hash(_active(current)["quote"]["payload"]) != rh or current["shopper_confirmed"] != cur_hash:
            raise WallError("authority_mismatch", "The request or policy changed; confirm the current revision.")
        inp.mandate = m
        inp.now = now()
        inp.period_spent = store.spent(p["tenant_id"], store.period_key(m["policy"]["hard_period"]))
        inp.auto_spent_today = store.auto_spent_today(p["tenant_id"], store.day_key())
        inp.standing_last_use = {e["entry_id"]: store.standing_last_use(p["tenant_id"], e["entry_id"]) for e in m.get("standing_list", [])}
        inp.duplicate_active = bool(db.one("SELECT 1 FROM operations WHERE tenant_id=? AND revision_hash=? AND proposal_id!=? AND status NOT IN ('DECLINED','EXPIRED','FAILED','CANCELED_BEFORE_DISPATCH')", p["tenant_id"], rh, pid))
        fresh = evaluate(inp)
        if fresh.decision == "DENY" or (decision == "AUTO" and fresh.decision != "AUTO") or (decision == "ASK" and current["payer_approved"] != cur_hash):
            _save(pid, status="DENIED" if fresh.decision == "DENY" else "AWAITING_PAYER_APPROVAL", payer_approved=None)
            audit("wall.reserve_refused", tenant_id=p["tenant_id"], subject=pid, outcome="DENY" if fresh.decision == "DENY" else "ASK", detail={"reason": "authority_recheck"})
            return view(get(pid))
        # re-check hard limits inside the write transaction (concurrency): no budget can be exceeded
        spent = c.execute("""SELECT COALESCE(SUM(CASE entry WHEN 'reserve' THEN amount WHEN 'release' THEN -amount
                             WHEN 'refund_credit' THEN -amount ELSE 0 END),0) FROM ledger WHERE tenant_id=? AND period_key=?""",
                          (p["tenant_id"], pkey)).fetchone()[0]
        if spent + q["total"] > m["policy"]["hard_period_max"]:
            c.execute("UPDATE proposals SET status='DENIED', updated_at=? WHERE proposal_id=?", (now(), pid))
            audit("wall.reserve_refused", tenant_id=p["tenant_id"], subject=pid, outcome="DENY", detail={"reason": "budget race"})
            return view(get(pid))
        c.execute("""INSERT INTO operations(operation_id,proposal_id,tenant_id,kind,mode,amount,status,decision,revision_hash,
                     grant_doc,period_key,day_key,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (op_id, pid, p["tenant_id"], "charge", mode, q["total"], "RESERVED", decision, rh, dumps(grant), pkey, dkey, now(), now()))
        c.execute("INSERT INTO ledger(tenant_id,operation_id,entry,amount,auto,period_key,day_key,at) VALUES(?,?,?,?,?,?,?,?)",
                  (p["tenant_id"], op_id, "reserve", q["total"], int(decision == "AUTO"), pkey, dkey, now()))
        for e in standing_entries or []:
            c.execute("INSERT INTO standing_usage(tenant_id,entry_id,operation_id,at) VALUES(?,?,?,?)", (p["tenant_id"], e, op_id, now()))
        c.execute("INSERT INTO outbox(kind,ref,payload,created_at) VALUES(?,?,?,?)", ("payment_grant", op_id, dumps({"grant": grant}), now()))
        c.execute("UPDATE proposals SET status='PAYMENT_PENDING', operation_id=?, updated_at=? WHERE proposal_id=?", (op_id, now(), pid))
        audit("wall.reserved_and_granted", tenant_id=p["tenant_id"], subject=pid, outcome=decision,
              detail={"operation_id": op_id, "amount": q["total"], "mode": mode, "period": pkey, "grant_kid": grant["kid"],
                      "revision_hash": rh[:16]})
    kick()
    return view(get(pid))


def _release(c, op: dict) -> None:
    """Release a reservation exactly once (UNIQUE(operation_id, entry))."""
    c.execute("""INSERT OR IGNORE INTO ledger(tenant_id,operation_id,entry,amount,auto,period_key,day_key,at)
                 SELECT tenant_id,operation_id,'release',amount,auto,period_key,day_key,? FROM ledger
                 WHERE operation_id=? AND entry='reserve'""", (now(), op["operation_id"]))
    c.execute("UPDATE standing_usage SET released=1 WHERE operation_id=?", (op["operation_id"],))


# ------------------------------------------------------------------ claim (payments → Wall, right before calling Flitt)

def claim(op_id: str, revision_hash: str) -> dict:
    # One SQL serialization point for pause, consent, cancel, policy and single-use claim.
    with LOCK, db.tx() as c:
        op = db.one("SELECT * FROM operations WHERE operation_id=?", op_id)
        def refuse(reason):
            audit("wall.claim", tenant_id=op["tenant_id"] if op else None, actor="payments", subject=op_id, outcome="BLOCKED", detail={"reason": reason})
            return {"ok": False, "reason": reason}
        if not op:
            return refuse("unknown_operation")
        if op["revision_hash"] != revision_hash:
            return refuse("revision_mismatch")
        if op["claimed"]:
            return refuse("already_claimed")
        if op["status"] != "RESERVED":
            return refuse("not_reserved")
        m = store.mandate(op["tenant_id"])
        reason = "paused" if not m or m.get("paused") else None
        if m and (op["period_key"] != store.period_key(m["policy"]["hard_period"]) or op["day_key"] != store.day_key()):
            reason = "budget_period_changed"
        grant = loads(op["grant_doc"])["payload"]
        if grant.get("expires_at", 0) <= now():
            reason = "grant_expired"
        if not reason and op["kind"] == "charge":
            p = get(op["proposal_id"])
            q = _active(p)["quote"]["payload"]
            current_hash = authority_hash(op["tenant_id"], q)
            if p["status"] != "PAYMENT_PENDING" or object_hash(q) != revision_hash:
                reason = "request_changed"
            elif p["shopper_confirmed"] != current_hash or (op["decision"] == "ASK" and p["payer_approved"] != current_hash):
                reason = "authority_changed"
            else:
                inp, _ = build_inputs(op["tenant_id"], _active(p)["quote"], exclude_proposal=p["proposal_id"])
                inp.period_spent -= op["amount"]  # own reservation is already in the ledger
                if op["decision"] == "AUTO":
                    inp.auto_spent_today -= op["amount"]
                inp.standing_last_use = {row["entry_id"]: row["at"] for row in db.all(
                    "SELECT entry_id,MAX(at) at FROM standing_usage WHERE tenant_id=? AND operation_id!=? AND released=0 GROUP BY entry_id",
                    op["tenant_id"], op_id)}
                out = evaluate(inp)
                if out.decision == "DENY" or (op["decision"] == "AUTO" and out.decision != "AUTO"):
                    reason = out.deny_code or "automatic_authority_changed"
        if reason:
            c.execute("UPDATE operations SET status='CANCELED_BEFORE_DISPATCH', reason=?, updated_at=? WHERE operation_id=?", (reason, now(), op_id))
            _release(c, op)
            if op["proposal_id"]:
                c.execute("UPDATE proposals SET status='CANCELED', updated_at=? WHERE proposal_id=?", (now(), op["proposal_id"]))
            audit("wall.claim", tenant_id=op["tenant_id"], actor="payments", subject=op_id, outcome="BLOCKED", detail={"reason": reason})
            return {"ok": False, "reason": reason}
        c.execute("UPDATE operations SET claimed=1, updated_at=? WHERE operation_id=? AND claimed=0", (now(), op_id))
        audit("wall.claim", tenant_id=op["tenant_id"], actor="payments", subject=op_id, outcome="CLAIMED",
              detail={"rechecked": ["pause", "current policy", "exact consent", "signature", "expiry", "budgets", "revision"], "proposal_id": op["proposal_id"]})
        return {"ok": True, "reason": None}


# ------------------------------------------------------------------ payment events (payments → Wall)

def on_event(ev: dict) -> dict:
    with LOCK, db.tx() as c:
        inserted = db.exec("INSERT OR IGNORE INTO events_seen(event_id, at) VALUES(?,?)", ev["event_id"], now())
        if not inserted.rowcount:
            return {"ok": True, "duplicate": True}
        kind, st = ev.get("kind"), ev.get("status")
        if kind == "enrollment":
            audit("payments.enrollment", actor="payments", subject=ev.get("payer_id"), outcome=st,
                  detail={"card_mask": ev.get("card_mask")})
            return {"ok": True}
        if kind == "refund":
            return _on_refund_event(ev, c)
        op = db.one("SELECT * FROM operations WHERE operation_id=?", ev.get("operation_id"))
        if not op:
            audit("payments.event_unknown_op", actor="payments", subject=ev.get("operation_id"), outcome="ignored", detail=ev)
            return {"ok": True}
        prov = ev.get("provider") or {}
        terminal = {"PAID", "DECLINED", "EXPIRED", "FAILED", "CANCELED_BEFORE_DISPATCH"}
        if op["status"] in terminal and st != op["status"]:
            # monotonic: a late / reordered provider event never moves a settled operation backwards
            audit("payments.stale_event_ignored", tenant_id=op["tenant_id"], actor="payments", subject=op["operation_id"],
                  outcome="ignored", detail={"current": op["status"], "event_status": st})
            return {"ok": True, "ignored": True}
        if op["status"] == st and st != "AWAITING_PAYER":
            return {"ok": True, "duplicate_status": True}
        updates = {"status": st, "provider": dumps(prov), "updated_at": now()}
        if ev.get("checkout_url"):
            updates["checkout_url"] = ev["checkout_url"]
        pid = op["proposal_id"]
        c.execute(f"UPDATE operations SET {', '.join(k + '=?' for k in updates)} WHERE operation_id=?", (*updates.values(), op["operation_id"]))
        if st == "PAID":
            if not ev.get("verified") or ev.get("amount") != op["amount"] or ev.get("currency") != "GEL":
                c.execute("UPDATE operations SET status='UNKNOWN', reason='unverified or mismatched PAID event' WHERE operation_id=?", (op["operation_id"],))
                st = "UNKNOWN"
            else:
                c.execute("INSERT OR IGNORE INTO ledger(tenant_id,operation_id,entry,amount,auto,period_key,day_key,at) VALUES(?,?,?,?,?,?,?,?)",
                          (op["tenant_id"], op["operation_id"], "capture", op["amount"], int(op["decision"] == "AUTO"), op["period_key"], op["day_key"], now()))
        if st in ("DECLINED", "EXPIRED", "FAILED", "CANCELED_BEFORE_DISPATCH"):
            _release(c, op)
        pstat = {"PAID": "PAID", "DECLINED": "DECLINED", "EXPIRED": "EXPIRED", "FAILED": "DECLINED", "UNKNOWN": "UNKNOWN",
                 "CANCELED_BEFORE_DISPATCH": "CANCELED", "AWAITING_PAYER": "BANK_AUTH", "PROCESSING": "PAYMENT_PENDING"}.get(st)
        if pid and pstat:
            c.execute("UPDATE proposals SET status=?, updated_at=? WHERE proposal_id=?", (pstat, now(), pid))
        audit("payments.event", tenant_id=op["tenant_id"], actor="payments", subject=op["operation_id"], outcome=st,
              detail={"verified": ev.get("verified"), "provider": prov, "amount": ev.get("amount")})
        m = store.mandate(op["tenant_id"])
        if st == "PAID" and pid:
            _complete_order(pid, op)
            notify(m["payer"]["user_id"], op["tenant_id"], "paid", f"გადახდილია {gel(op['amount'])} (სატესტო)", f"Paid {gel(op['amount'])} (sandbox)", "/admin")
        elif st == "DECLINED" and pid:
            notify(m["payer"]["user_id"], op["tenant_id"], "declined", "გადახდა ვერ შესრულდა, თანხა არ ჩამოჭრილა", "Payment declined — no charge", "/admin")
        return {"ok": True}


def _complete_order(pid: str, op: dict) -> None:
    p = get(pid)
    q = _active(p)["quote"]["payload"]
    att = signer().sign({"type": "payment_attestation", "checkout_id": q["checkout_id"], "revision": q["revision"],
                         "revision_hash": op["revision_hash"], "operation_id": op["operation_id"], "amount": op["amount"],
                         "currency": "GEL", "verified_at": now()})
    try:
        r = merchant.post(f"/acp/checkout_sessions/{q['checkout_id']}/complete", json={"payment_attestation": att},
                          headers={"Idempotency-Key": f"complete-{op['operation_id']}"})
        if r.status_code in (200, 201):
            _save(pid, order_id=r.json().get("order_id"))
            audit("merchant.order_completed", tenant_id=p["tenant_id"], subject=pid, outcome="ok", detail={"order_id": r.json().get("order_id")})
        else:
            audit("merchant.order_complete_failed", tenant_id=p["tenant_id"], subject=pid, outcome=str(r.status_code), detail={"body": r.text[:300]})
    except Exception as e:  # noqa: BLE001
        audit("merchant.order_complete_failed", tenant_id=p["tenant_id"], subject=pid, outcome="error", detail={"error": str(e)[:200]})


# ------------------------------------------------------------------ returns & refunds

def open_return(tenant_id: str, pid: str, reason_code: str, words: str) -> dict:
    with LOCK:
        p = get(pid)
        if p["tenant_id"] != tenant_id:
            raise WallError("not_your_proposal", "Not yours", 403)
        if p["status"] not in ("PAID",):
            raise WallError("not_returnable", f"Order is {p['status']}; only paid orders can be returned")
        existing = db.one("SELECT * FROM returns WHERE proposal_id=? AND status NOT IN ('REJECTED','REFUND_FAILED')", pid)
        if existing:
            return view(p)
        op = db.one("SELECT * FROM operations WHERE operation_id=?", p["operation_id"])
        q = _active(p)["quote"]["payload"]
        r = merchant.post("/returns", json={"checkout_id": q["checkout_id"], "order_id": p["order_id"] or "", "operation_id": op["operation_id"],
                                             "paid_amount": op["amount"], "reason_code": reason_code, "shopper_words": words[:300]},
                          headers={"Idempotency-Key": f"return-{pid}"})
        if r.status_code not in (200, 201):
            raise WallError("merchant_return_failed", r.text[:200], 502)
        case = r.json()
        auth = case.get("refund_authorization")
        status = case["status"]
        amount = None
        if auth:
            try:
                a = verify_envelope(auth, public_keys()["merchant"])
                assert store.merchant_kids().get(a["merchant_id"]) == auth["kid"], "key not pinned for merchant"
                assert a["type"] == "refund_authorization" and a["operation_id"] == op["operation_id"], "wrong payment"
                assert a["currency"] == "GEL" and 0 < a["amount"] <= op["amount"], "amount out of range"
                amount = a["amount"]
            except (SecurityError, AssertionError, KeyError) as e:
                audit("wall.refund_authorization_rejected", tenant_id=tenant_id, subject=pid, outcome="DENY", detail={"error": str(e)})
                raise WallError("bad_refund_authorization", str(e))
        db.exec("INSERT INTO returns(case_id,proposal_id,tenant_id,status,amount,authorization,reason_code,shopper_words,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                case["case_id"], pid, tenant_id, status, amount, dumps(auth), reason_code, words[:300], now(), now())
        audit("return.opened", tenant_id=tenant_id, subject=pid, outcome=status, detail={"case_id": case["case_id"], "amount": amount})
        if status == "APPROVED" and amount:
            rf_id = new_id("rf")
            grant = signer().sign({"type": "refund_grant", "aud": "payments", "refund_id": rf_id, "operation_id": op["operation_id"],
                                   "case_id": case["case_id"], "amount": amount, "currency": "GEL", "expires_at": now() + 900,
                                   "nonce": secrets.token_hex(12)})
            with db.tx() as c:
                c.execute("UPDATE returns SET refund_id=?, status='REFUND_PENDING' WHERE case_id=?", (rf_id, case["case_id"]))
                c.execute("UPDATE proposals SET status='REFUND_PENDING', return_case=?, updated_at=? WHERE proposal_id=?", (case["case_id"], now(), pid))
                c.execute("INSERT INTO outbox(kind,ref,payload,created_at) VALUES(?,?,?,?)", ("refund_grant", rf_id, dumps({"grant": grant}), now()))
            audit("wall.refund_granted", tenant_id=tenant_id, subject=pid, outcome="ok",
                  detail={"refund_id": rf_id, "amount": amount, "destination": "original payment only"})
            kick()
        else:
            _save(pid, status="RETURN_REVIEW", return_case=case["case_id"])
        return view(get(pid))


def _on_refund_event(ev: dict, c) -> dict:
    ret = db.one("SELECT * FROM returns WHERE refund_id=?", ev.get("refund_id"))
    if not ret:
        return {"ok": True}
    st = ev["status"]
    if ret["status"] == "REFUNDED":
        return {"ok": True, "duplicate_status": True}
    expected_op = get(ret["proposal_id"])["operation_id"]
    if st == "REFUNDED" and (not ev.get("verified") or ev.get("amount") != ret["amount"] or ev.get("currency") != "GEL" or ev.get("operation_id") != expected_op):
        audit("payments.refund_event", tenant_id=ret["tenant_id"], actor="payments", subject=ret["refund_id"], outcome="UNKNOWN",
              detail={"reason": "refund_verification_mismatch"})
        return {"ok": True, "ignored": True}
    c.execute("UPDATE returns SET status=?, updated_at=? WHERE case_id=?", (st, now(), ret["case_id"]))
    if st == "REFUNDED" and ev.get("verified"):
        op = c.execute("SELECT * FROM operations WHERE operation_id=?", (ev["operation_id"],)).fetchone()
        # budget restored only after verified reversal, credited to the ORIGINAL period
        c.execute("INSERT OR IGNORE INTO ledger(tenant_id,operation_id,entry,amount,auto,period_key,day_key,at) VALUES(?,?,?,?,?,?,?,?)",
                  (op["tenant_id"], op["operation_id"], "refund_credit", ret["amount"], 0, op["period_key"], op["day_key"], now()))
        c.execute("UPDATE proposals SET status='REFUNDED', updated_at=? WHERE proposal_id=?", (now(), ret["proposal_id"]))
    elif st == "REFUND_FAILED":
        c.execute("UPDATE proposals SET status='PAID', updated_at=? WHERE proposal_id=?", (now(), ret["proposal_id"]))
    audit("payments.refund_event", tenant_id=ret["tenant_id"], actor="payments", subject=ret["refund_id"], outcome=st,
          detail={"verified": ev.get("verified"), "provider": ev.get("provider")})
    if st == "REFUNDED":
        m = store.mandate(ret["tenant_id"])
        notify(m["payer"]["user_id"], ret["tenant_id"], "refunded", f"დაბრუნდა {gel(ret['amount'])} (სატესტო)", f"Refunded {gel(ret['amount'])} (sandbox)", "/admin")
    return {"ok": True}


def safety_alert(tenant_id: str, kind: str, summary: str) -> bool:
    m = store.mandate(tenant_id)
    notify(m["payer"]["user_id"], tenant_id, "safety", "უსაფრთხოების გაფრთხილება: " + summary[:200], "Safety alert: " + summary[:200], "/admin")
    audit("safety.alert", tenant_id=tenant_id, actor="agent", subject=kind, outcome="payer_notified", detail={"summary": summary[:300]})
    return True


# ------------------------------------------------------------------ outbox dispatcher + expiry sweep

_wake = threading.Event()


def kick() -> None:
    _wake.set()


def _dispatch_once() -> None:
    rows = db.all("SELECT * FROM outbox WHERE status='pending' ORDER BY id LIMIT 10")
    for row in rows:
        body = loads(row["payload"])
        path = "/internal/operations" if row["kind"] == "payment_grant" else "/internal/refunds"
        try:
            r = payments.post(path, json=body, timeout=40)
        except Exception as e:  # noqa: BLE001
            db.exec("UPDATE outbox SET attempts=attempts+1, last_error=? WHERE id=?", str(e)[:200], row["id"])
            continue
        if r.status_code in (200, 201):
            db.exec("UPDATE outbox SET status='sent', attempts=attempts+1 WHERE id=?", row["id"])
            v = r.json()
            if row["kind"] == "payment_grant":
                st = v.get("status")
                if v.get("checkout_url"):
                    db.exec("UPDATE operations SET checkout_url=? WHERE operation_id=?", v["checkout_url"], row["ref"])
                op = db.one("SELECT * FROM operations WHERE operation_id=?", row["ref"])
                if op and op["status"] == "RESERVED":
                    on_event({"event_id": f"dispatch-{row['ref']}-{st}", "kind": "operation", "operation_id": row["ref"], "status": st,
                              "amount": v.get("amount"), "currency": v.get("currency"), "verified": False,
                              "provider": v.get("provider") or {}, "checkout_url": v.get("checkout_url")}) if st != "PAID" else None

        elif 400 <= r.status_code < 500:
            db.exec("UPDATE outbox SET status='rejected', attempts=attempts+1, last_error=? WHERE id=?", r.text[:300], row["id"])
            if row["kind"] == "payment_grant":
                op = db.one("SELECT * FROM operations WHERE operation_id=?", row["ref"])
                with db.tx() as c:
                    c.execute("UPDATE operations SET status='FAILED', reason=? WHERE operation_id=?", (r.text[:200], row["ref"]))
                    _release(c, op)
                    c.execute("UPDATE proposals SET status='DECLINED', updated_at=? WHERE proposal_id=?", (now(), op["proposal_id"]))
                audit("payments.rejected_grant", tenant_id=op["tenant_id"], subject=row["ref"], outcome="released", detail={"body": r.text[:300]})
            else:
                ret = db.one("SELECT * FROM returns WHERE refund_id=?", row["ref"])
                if ret:
                    with db.tx() as c:
                        c.execute("UPDATE returns SET status='REFUND_FAILED', updated_at=? WHERE case_id=?", (now(), ret["case_id"]))
                        c.execute("UPDATE proposals SET status='PAID', updated_at=? WHERE proposal_id=?", (now(), ret["proposal_id"]))
                    audit("payments.rejected_refund", tenant_id=ret["tenant_id"], subject=row["ref"], outcome="REFUND_FAILED",
                          detail={"body": r.text[:300], "budget": "unchanged (restored only after a verified reversal)"})
        else:
            db.exec("UPDATE outbox SET attempts=attempts+1, last_error=? WHERE id=?", r.text[:200], row["id"])


def _sweep() -> None:
    for p in db.all(f"SELECT * FROM proposals WHERE status IN ({','.join('?' * len(ACTIVE_STATES))})", *ACTIVE_STATES):
        _expire_if_needed(p)
    # ask payments for fresh status of in-flight operations (works without public callbacks on localhost)
    for op in db.all("SELECT operation_id FROM operations WHERE status IN ('AWAITING_PAYER','PROCESSING','UNKNOWN') AND updated_at < ?", now() - 4):
        try:
            payments.post(f"/internal/operations/{op['operation_id']}/refresh", timeout=20)
            db.exec("UPDATE operations SET updated_at=? WHERE operation_id=?", now(), op["operation_id"])
        except Exception:  # noqa: BLE001
            pass


def worker() -> None:
    while True:
        _wake.wait(timeout=2.0)
        _wake.clear()
        try:
            _dispatch_once()
            _sweep()
        except Exception as e:  # noqa: BLE001
            try:
                audit("wall.worker_error", outcome="error", detail={"error": str(e)[:300]})
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0.2)


def start_worker() -> None:
    threading.Thread(target=worker, daemon=True, name="wall-outbox").start()
