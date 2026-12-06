"""Read-only observer surface and durable broker event receipt."""
import re
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from apps.wall import auth, store
from packages.contracts.config import env
from packages.contracts.svc import service_guard
from packages.security.privacy import VERSION

router = APIRouter()


class SecurityEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(pattern=r"^t_[A-Za-z0-9_-]{1,80}$")
    trace_id: str = Field(pattern=r"^tr_[a-f0-9]{24}$")
    stage: str = Field(pattern=r"^(input|content|tool)$")
    decision: str = Field(pattern=r"^(CHECKED|REVIEW|REDACTED|QUARANTINED|BLOCKED|PERMITTED|EXECUTED)$")
    reason: str = Field(pattern=r"^[a-z_]{1,80}$")
    detail: dict = Field(default_factory=dict)


@router.post("/internal/security/events")
def ingest(body: SecurityEvent, caller=Depends(service_guard(auth.SEC, {"firewall"}))):
    if not store.mandate(body.tenant_id):
        raise HTTPException(403)
    # Metadata only. The broker never sends raw input or arguments here.
    detail = {k: v for k, v in body.detail.items() if k in {"tool", "endpoint", "proposal_id", "findings", "signals", "cues"}}
    store.audit("firewall." + body.stage, tenant_id=body.tenant_id, actor="firewall", subject=body.trace_id,
                outcome=body.decision, detail={"reason": body.reason, **detail, "rules_version": "rules-2", "dlp_version": VERSION})
    return {"ok": True}


def observer(request):
    s = auth.session(request, "observer") or auth.session(request, "payer")
    if not s:
        raise HTTPException(401)
    return s


@router.get("/security")
def page(request: Request):
    if not (auth.session(request, "observer") or auth.session(request, "payer")):
        return RedirectResponse("/login?role=observer&next=/security", status_code=303)
    return HTMLResponse(Path(__file__).with_name("security.html").read_text(encoding="utf-8"),
                        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"})


@router.get("/security/api/events")
def events(request: Request, after: int = 0, epoch: str = ""):
    s = observer(request)
    current_epoch = store.db.one("SELECT v FROM lab_state WHERE k='audit_epoch'")
    current_epoch = current_epoch["v"] if current_epoch else "legacy"
    if epoch and epoch != current_epoch:
        after = 0
    query = "SELECT * FROM audit WHERE id>?"
    args = [max(after, 0)]
    if s["role"] != "observer":
        query += " AND tenant_id=?"
        args.append(s["tenant_id"])
    rows = store.db.all(query + " ORDER BY id LIMIT 200", *args)
    out = []
    for row in rows:
        raw = store.loads(row["detail"]) or {}
        safe_keys = {"reason", "deny_code", "tool", "endpoint", "proposal_id", "operation_id", "checkout_id", "amount", "mode", "revision_hash", "findings", "signals", "rules_version", "dlp_version", "rechecked", "flags", "classifier", "verified"}
        detail = {k: v for k, v in raw.items() if k in safe_keys}
        if isinstance(raw.get("checks"), list):
            detail["checks"] = [{k: check[k] for k in ("n", "name", "result") if k in check} for check in raw["checks"] if isinstance(check, dict)]
        subject = row["subject"] or ""
        if not re.fullmatch(r"(?:tr|prop|pr|p|op|cs)_[A-Za-z0-9_-]{1,100}", subject):
            subject = ""
        outcome = row["outcome"] or "recorded"
        out.append({"id": row["id"], "at": row["at"], "kind": row["kind"], "subject": subject,
                    "tenant": row["tenant_id"], "outcome": outcome, "detail": detail})
    return {"events": out, "cursor": rows[-1]["id"] if rows else max(after, 0), "epoch": current_epoch, "has_more": len(rows) == 200,
            "coverage": {"rules": "rules-2", "dlp": VERSION, "prompt_guard": "not installed / not evaluated",
                         "classifier": "configured (availability shown per check)" if env("OPENAI_API_KEY") and env("OJK_CLASSIFIER", "1") != "0" else "disabled",
                         "network": "local processes; OS egress isolation not enforced", "georgian": "synthetic regression suite; native review pending"}}
