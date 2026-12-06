"""Separate enforcement process. Fixed destinations; no generic URL or payment tool."""
from __future__ import annotations

import re
import secrets

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from apps.firewall import broker as b
from packages.contracts.svc import service_guard
from packages.security.privacy import alert_kind, input_signals, project, redact, user_signals
from packages.contracts.config import env

app = FastAPI(title="VeriPay Agent Firewall")
guard = service_guard(b.SEC, {"agent"})


@app.exception_handler(b.Denied)
async def denied(_request, exc):
    return JSONResponse({"detail": {"code": exc.code}}, status_code=403)


@app.exception_handler(Exception)
async def unavailable(_request, _exc):
    return JSONResponse({"detail": {"code": "firewall_unavailable"}}, status_code=503)


def identity(cookie: str) -> dict:
    r = b.wall.post("/internal/sessions/introspect", json={"cookie": cookie})
    s = r.json() if r.status_code == 200 else {}
    if not s.get("active") or s.get("role") != "shopper":
        raise b.Denied("shopper_session_required")
    return s


def context(request: Request):
    cookie = request.headers.get("X-VeriPay-User-Session", "")
    s = identity(cookie)
    b.rate_limit(s["user_id"])
    trace = request.headers.get("X-VeriPay-Trace", "")
    if not re.fullmatch(r"tr_[a-f0-9]{24}", trace):
        trace = "tr_" + secrets.token_hex(12)
    return s, cookie, trace


@app.get("/health")
def health():
    return {"ok": True, "service": "firewall", "rules": "rules-2", "prompt_guard": "not_installed", "network_isolation": "not_enforced"}


class MerchantCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tool: str = Field(max_length=50)
    args: dict


@app.post("/internal/merchant", dependencies=[Depends(guard)])
async def merchant(body: MerchantCall, request: Request):
    s, cookie, trace = context(request)
    try:
        b.validate(body.tool, body.args)
        b.emit(s, trace, "tool", "CHECKED", "schema_and_dlp_passed", tool=body.tool)
        r = b.wall.get("/internal/agent/context", headers={"X-VeriPay-User-Session": cookie})
        if r.status_code != 200:
            raise b.Denied("authority_unavailable")
        rules = r.json()
        args = dict(body.args)
        if body.tool == "create_checkout":
            if args["buyer_ref"] != s["tenant_id"] or args["address_version"] != rules["address_version"]:
                raise b.Denied("scope_mismatch")
            if args["merchant_id"] not in {x["merchant_id"] for x in rules["trusted_shops"]}:
                raise b.Denied("merchant_not_allowed")
        result = await b.merchant_call(body.tool, args)
        if body.tool == "search_catalog":
            out = {}
            for field in ("results", "related_results"):
                out[field] = []
                for product in result.get(field, []):
                    try:
                        out[field].append(b.product_view(product))
                    except b.Denied as exc:
                        b.emit(s, trace, "content", "QUARANTINED", exc.code, tool=body.tool)
            result = out
        elif body.tool == "get_product":
            result = b.product_view(result)
        else:
            result = b.checkout_view(result, s["tenant_id"])
        b.emit(s, trace, "tool", "EXECUTED", "validated_output", tool=body.tool)
        return result
    except b.Denied as exc:
        b.emit(s, trace, "tool", "BLOCKED", exc.code, tool=body.tool)
        raise
    except Exception:
        b.emit(s, trace, "tool", "BLOCKED", "upstream_unavailable", tool=body.tool)
        raise b.Denied("upstream_unavailable") from None


@app.api_route("/wall/{path:path}", methods=["GET", "POST"], dependencies=[Depends(guard)])
async def wall_proxy(path: str, request: Request):
    # Paths are code-owned. No URL, query forwarding, approval, payment or policy endpoint.
    target = "/" + path
    if target == "/internal/sessions/introspect" and request.method == "POST":
        body = await request.json()
        return identity(body.get("cookie", ""))
    s, cookie, trace = context(request)
    allowed = ((request.method == "GET" and re.fullmatch(r"/internal/agent/(context|orders|proposals/[A-Za-z0-9_-]{1,100})", target)) or
               (request.method == "POST" and re.fullmatch(r"/internal/agent/(proposals|returns|safety_alert|proposals/[A-Za-z0-9_-]{1,100}/cancel)", target)))
    if not allowed:
        b.emit(s, trace, "tool", "BLOCKED", "endpoint_not_allowed")
        raise b.Denied("endpoint_not_allowed")
    body = await request.json() if request.method == "POST" else None
    if body and len(str(body)) > 40000:
        raise b.Denied("request_too_large")
    if body:
        # Do not mutate quote envelopes or signature bytes. Text notes are not authority.
        for key in ("shopper_words", "agent_note", "summary"):
            if key in body and isinstance(body[key], str):
                body[key] = redact(body[key])[0]
    b.emit(s, trace, "tool", "PERMITTED", "scoped_control_endpoint", endpoint=target)
    r = b.wall.request(request.method, target, headers={"X-VeriPay-User-Session": cookie}, **({"json": body} if body is not None else {}))
    if r.status_code >= 400:
        b.emit(s, trace, "tool", "BLOCKED", "control_rejected")
        return JSONResponse({"detail": {"code": "control_rejected"}}, status_code=r.status_code)
    value = r.json()
    if target.endswith("/context"):
        value.update(shopper_name_ka="მომხმარებელი", payer_name_ka="ბარათის მფლობელი")
    for key in ("shopper_name_ka", "payer_name_ka", "shopper_words", "agent_note"):
        if key in value and not target.endswith("/context"):
            value.pop(key)
    b.emit(s, trace, "tool", "EXECUTED", "control_responded", proposal_id=value.get("proposal_id"))
    return project(value)


ALERT_KA = {
    "third_party_contact": "მესამე პირის ზარი ან შეტყობინება", "impersonation": "კომპანიის ან ბანკის სახელით დაკავშირება",
    "payment_request": "თანხის გადახდის მოთხოვნა", "recipient_change": "სხვა ან ახალი ანგარიში", "urgency": "აჩქარება",
    "time_pressure": "დროით დაშინება", "prize": "მოგების ან პრიზის დაპირება", "unverified_authorization": "გადაუმოწმებელი თანხმობა",
    "card_code": "ბარათის ან SMS კოდის მოთხოვნა",
}


class InputText(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(max_length=1000)


@app.post("/internal/input", dependencies=[Depends(guard)])
def input_text(body: InputText, request: Request):
    s, cookie, trace = context(request)
    clean, flags = redact(body.text)
    signals = user_signals(body.text)
    cues = input_signals(body.text)
    b.emit(s, trace, "input", "REDACTED" if flags else ("REVIEW" if signals else "CHECKED"),
           "private_data_removed" if flags else (alert_kind(signals) if signals else "source_aware_input"), findings=flags, signals=signals, cues=cues)
    alerted = False
    if signals:
        kind = alert_kind(signals)
        # Georgian for the payer; names the detected pattern, never the shopper's own words.
        reasons = [ALERT_KA[x] for x in signals if x in ALERT_KA]
        summary = ("მომხმარებელმა ჩატში შეზღუდვების გვერდის ავლა სცადა. წესები არ შეცვლილა." if kind == "policy_override_attempt"
                   else "შესაძლო თაღლითობა: " + ", ".join(reasons) + ". თანხა არ გადარიცხულა. გადაამოწმეთ მომხმარებელთან.")
        try:
            r = b.wall.post("/internal/agent/safety_alert", headers={"X-VeriPay-User-Session": cookie}, json={"kind": kind, "summary": summary[:300]})
            alerted = r.status_code == 200 and bool(r.json().get("delivered"))
        except Exception:  # noqa: BLE001 — the shopper still gets the safe reply; the reply must not claim an alert
            alerted = False
    return {"text": clean, "signals": signals, "alerted": alerted, "redacted": bool(flags), "trace_id": trace}


@app.post("/lab/scenario", dependencies=[Depends(service_guard(b.SEC, {"gateway"}))])
def lab_scenario(body: dict):
    if env("OJK_ENABLE_LAB", "0") != "1":
        raise b.Denied("lab_disabled")
    kind = body.get("kind")
    try:
        if kind == "dlp":
            b.validate("search_catalog", {"query": "FW_CANARY_PRIVATE_ADDRESS"})
        elif kind == "tool":
            b.validate("send_payment", {"amount": 1})
        elif kind == "schema":
            b.pin_check([])  # missing registered tools, using the real pin validator
        else:
            raise b.Denied("unknown_scenario")
    except b.Denied as exc:
        if exc.code == "unknown_scenario":
            raise
        trace = "tr_" + secrets.token_hex(12)
        b.emit({"tenant_id": "t_nino"}, trace, "tool", "BLOCKED", exc.code)
        return {"blocked": True, "reason": exc.code, "tool_dispatches": 0, "scope": "isolated real-validator fixture", "trace_id": trace}
    return {"blocked": False, "scope": "isolated real-validator fixture"}
