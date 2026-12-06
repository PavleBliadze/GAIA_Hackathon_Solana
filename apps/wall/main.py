"""Wall service: the independent control layer (no LLM). Payer UI, console, shopper consent endpoints,
agent-facing internal API, payments-facing claim/events, lab hooks."""
from __future__ import annotations

import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import BaseModel, ConfigDict, Field

from apps.wall import auth, engine, store
from apps.wall.engine import WallError
from apps.wall.policy import gel
from apps.wall.store import audit, db, dumps, loads, now
from packages.contracts.svc import service_guard
from packages.security import sha256_hex

SEC = auth.SEC
TPL = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"), autoescape=select_autoescape(["html"]))
TPL.filters["gel"] = gel
import json as _json
_IMG = {x["sku"]: "/media/" + x["image"] for x in _json.loads((store.FIXTURES / "catalogs/catalog.json").read_text(encoding="utf-8"))["products"]}
TPL.globals["img"] = lambda sku: _IMG.get(sku, "/static/icon.svg")
TPL.filters["dt"] = lambda t: store.datetime.fromtimestamp(t, store.TBILISI).strftime("%d.%m %H:%M:%S") if t else ""


@asynccontextmanager
async def lifespan(app):
    if not db.one("SELECT 1 FROM users LIMIT 1"):
        store.seed()
    store.vault.migrate(db)
    store.ensure_observer()
    engine.start_worker()
    yield


app = FastAPI(title="VeriPay Wall", lifespan=lifespan)
from apps.wall import admin as _admin  # noqa: E402
app.include_router(_admin.router)
from apps.wall import security_ui as _security_ui
app.include_router(_security_ui.router)
from_agent = service_guard(SEC, {"firewall"})
from_payments = service_guard(SEC, {"payments"})
from_gateway = service_guard(SEC, {"gateway"})


@app.exception_handler(WallError)
async def wall_error(_req: Request, e: WallError):
    return JSONResponse({"detail": {"code": e.code, "message": e.message}}, status_code=e.status)


def render(name: str, **ctx) -> HTMLResponse:
    return HTMLResponse(TPL.get_template(name).render(**ctx))


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


@app.get("/health")
def health():
    return {"ok": True, "service": "wall"}


# =================================================================== login / sessions
HOME = {"shopper": "/app", "payer": "/admin", "operator": "/console", "observer": "/security"}


@app.get("/login", response_class=HTMLResponse)
def login_page(role: str = "payer", next: str = "", error: str = ""):
    return render("login.html", role=role, next=next, error=error)


@app.post("/login")
async def login(request: Request):
    f = await request.form()
    u = db.one("SELECT * FROM users WHERE user_id=?", str(f.get("username", "")).strip().lower())
    if not u or not store.pw_check(str(f.get("password", "")), u["pw_hash"]):
        audit("auth.login_failed", actor=str(f.get("username", ""))[:40], outcome="denied")
        return RedirectResponse(f"/login?role={f.get('role', 'payer')}&error=1", status_code=303)
    return _start_session(u, str(f.get("next") or ""))


def _start_session(u: dict, nxt: str):
    name, val = auth.issue(u)
    audit("auth.login", tenant_id=u["tenant_id"], actor=u["user_id"], outcome="ok", detail={"role": u["role"]})
    target = nxt if nxt.startswith("/") and not nxt.startswith("//") else HOME[u["role"]]
    r = RedirectResponse(target, status_code=303)
    r.set_cookie(name, val, httponly=True, samesite="lax", max_age=auth.TTL, path="/")
    return r


@app.get("/invite/{token}")
def invite(token: str):
    th = sha256_hex(token.encode())
    with db.tx() as c:
        row = c.execute("SELECT * FROM invites WHERE token_hash=?", (th,)).fetchone()
        if not row or row["used_at"] or row["created_at"] < now() - 3600:
            return HTMLResponse("<p>This invite link is invalid or already used. Ask the lab page for a new one.</p>", status_code=403)
        c.execute("UPDATE invites SET used_at=? WHERE token_hash=?", (now(), th))
    u = db.one("SELECT * FROM users WHERE user_id=?", row["user_id"])
    return _start_session(u, "")


@app.post("/logout")
def logout(role: str = "payer"):
    r = RedirectResponse("/", status_code=303)
    r.delete_cookie(auth.COOKIE.get(role, "ojk_payer"), path="/")
    return r


@app.get("/w/session")
def session_info(request: Request, role: str = "shopper"):
    s = auth.session(request, role)
    if not s:
        return JSONResponse({"logged_in": False}, status_code=401)
    u = db.one("SELECT user_id,tenant_id,role,name_ka,name_en FROM users WHERE user_id=?", s["user_id"])
    m = store.mandate(s["tenant_id"]) if s["tenant_id"] else None
    return {"logged_in": True, **u, "csrf": s["csrf"], "persona": m and m["persona"],
            "voice": bool(m and m["shopper"].get("voice")), "payer_name_ka": m and m["payer"]["name_ka"]}


# =================================================================== shopper consent (browser → Wall directly)
class ConfirmBody(Strict):
    authority_hash: str
    csrf: str | None = None


class SuggestionBody(Strict):
    action: str
    authority_hash: str | None = None
    csrf: str | None = None


class ChangeOptionBody(Strict):
    alt_index: int = Field(ge=0, le=1)
    authority_hash: str
    current_hash: str


@app.post("/w/shopper/p/{pid}/option")
async def shopper_option(pid: str, body: ChangeOptionBody, request: Request):
    s = auth.require(request, "shopper")
    await auth.check_csrf(request, s)
    return engine.shopper_change_option(pid, s, body.alt_index, body.authority_hash, body.current_hash)


@app.get("/w/shopper/state")
def shopper_state(request: Request):
    s = auth.require(request, "shopper")
    rows = db.all("SELECT * FROM proposals WHERE tenant_id=? ORDER BY created_at DESC LIMIT 12", s["tenant_id"])
    notes = db.all("SELECT id,kind,text_ka,at FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 5", s["user_id"])
    vs = [engine.view(engine._expire_if_needed(p)) for p in rows]
    ready = bool((store.mandate(s["tenant_id"]) or {}).get("onboarded", True))
    return {"ready": ready, "proposals": vs, "notifications": notes, "version": sha256_hex(dumps([(v["proposal_id"], v["status"], v["updated_at"]) for v in vs]).encode())[:12]}


@app.post("/w/shopper/p/{pid}/confirm")
async def shopper_confirm(pid: str, body: ConfirmBody, request: Request):
    s = auth.require(request, "shopper")
    await auth.check_csrf(request, s)
    return engine.shopper_confirm(pid, s, body.authority_hash)


@app.post("/w/shopper/p/{pid}/suggestion")
async def shopper_suggestion(pid: str, body: SuggestionBody, request: Request):
    s = auth.require(request, "shopper")
    await auth.check_csrf(request, s)
    return engine.shopper_respond_suggestion(pid, s, body.action, body.authority_hash)


@app.post("/w/shopper/p/{pid}/cancel")
async def shopper_cancel(pid: str, request: Request):
    s = auth.require(request, "shopper")
    await auth.check_csrf(request, s)
    return engine.cancel(pid, actor=s["user_id"], tenant_id=s["tenant_id"])


# =================================================================== payer UI
def _payer(request: Request) -> dict | RedirectResponse:
    s = auth.session(request, "payer")
    if not s:
        return RedirectResponse(f"/login?role=payer&next={request.url.path}", status_code=303)
    return s


def _budget(tenant_id: str) -> dict:
    m = store.mandate(tenant_id)
    pol = m["policy"]
    pk = store.period_key(pol["hard_period"])
    spent = store.spent(tenant_id, pk)
    auto = store.auto_spent_today(tenant_id, store.day_key())
    return {"period": pk, "period_word_ka": "კვირის" if pol["hard_period"] == "week" else "თვის", "spent": spent,
            "max": pol["hard_period_max"], "remaining": max(0, pol["hard_period_max"] - spent),
            "pct": min(100, int(100 * spent / max(1, pol["hard_period_max"]))), "auto_today": auto,
            "auto_max": pol["auto_daily_max"], "auto_enabled": pol["auto_enabled"], "order_max": pol["hard_order_max"],
            "auto_order_max": pol["auto_order_max"]}


def _payer_ctx(s: dict) -> dict:
    m = store.mandate(s["tenant_id"])
    return {"s": s, "m": m, "budget": _budget(s["tenant_id"]), "csrf": s["csrf"]}


@app.get("/payer", response_class=HTMLResponse)
def payer_home(request: Request, enrolled: str = ""):
    s = _payer(request)
    if isinstance(s, RedirectResponse):
        return s
    rows = db.all("SELECT * FROM proposals WHERE tenant_id=? ORDER BY created_at DESC LIMIT 30", s["tenant_id"])
    vs = [engine.view(engine._expire_if_needed(p), for_role="payer") for p in rows]
    pending = [v for v in vs if v["status"] == "AWAITING_PAYER_APPROVAL"]
    pay_now = [v for v in vs if v["status"] == "BANK_AUTH" and v["operation"] and v["operation"]["checkout_url"]]
    notes = db.all("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 6", s["user_id"])
    return render("payer_home.html", **_payer_ctx(s), pending=pending, pay_now=pay_now, orders=vs, notes=notes,
                  enrolled=enrolled, card=_card(s["user_id"]), active="home")


def _card(payer_id: str) -> dict:
    try:
        r = engine.payments.get(f"/internal/enrollments/{payer_id}")
        return r.json() if r.status_code == 200 else {"status": "NONE"}
    except Exception:  # noqa: BLE001
        return {"status": "UNAVAILABLE"}


@app.get("/payer/api/version")
def payer_version(request: Request):
    s = auth.require(request, "payer")
    r = db.one("SELECT MAX(updated_at) u, COUNT(*) n FROM proposals WHERE tenant_id=?", s["tenant_id"])
    n = db.one("SELECT MAX(id) i FROM notifications WHERE user_id=?", s["user_id"])
    return {"v": f"{r['u']}-{r['n']}-{n['i']}"}


@app.get("/payer/p/{pid}", response_class=HTMLResponse)
def payer_proposal(pid: str, request: Request, error: str = ""):
    s = _payer(request)
    if isinstance(s, RedirectResponse):
        return s
    p = engine.get(pid)
    if p["tenant_id"] != s["tenant_id"]:
        raise HTTPException(403)
    v = engine.view(engine._expire_if_needed(p), for_role="payer")
    ledger = db.all("SELECT * FROM ledger WHERE operation_id=? ORDER BY id", v["operation"]["operation_id"]) if v["operation"] else []
    trail = db.all("SELECT * FROM audit WHERE subject IN (?,?) ORDER BY id", pid, (v["operation"] or {}).get("operation_id", "-"))
    return render("payer_proposal.html", **_payer_ctx(s), v=v, ledger=ledger, trail=trail, error=error,
                  merchants=store.trusted_skus()["registry"], active="home")


async def _payer_action(request: Request, pid: str, fn):
    s = auth.require(request, "payer")
    await auth.check_csrf(request, s)
    f = await request.form()
    try:
        fn(s, f)
    except WallError as e:
        return RedirectResponse(f"/payer/p/{pid}?error={e.message}", status_code=303)
    v = engine.view(engine.get(pid))
    if v["operation"] and v["operation"].get("checkout_url") and v["status"] == "BANK_AUTH":
        return RedirectResponse(v["operation"]["checkout_url"], status_code=303)
    return RedirectResponse(f"/payer/p/{pid}", status_code=303)


@app.post("/payer/p/{pid}/approve")
async def payer_approve(pid: str, request: Request):
    return await _payer_action(request, pid, lambda s, f: engine.payer_approve(pid, s, str(f.get("authority_hash"))))


@app.post("/payer/p/{pid}/suggest")
async def payer_suggest(pid: str, request: Request):
    return await _payer_action(request, pid, lambda s, f: engine.payer_suggest(pid, s, int(f.get("alt_index", -1)), str(f.get("authority_hash"))))


@app.post("/payer/p/{pid}/decline")
async def payer_decline(pid: str, request: Request):
    return await _payer_action(request, pid, lambda s, f: engine.payer_decline(pid, s))


@app.get("/payer/p/{pid}/pay")
def payer_pay(pid: str, request: Request):
    """Wait page for hosted checkout: redirects to Flitt once payments created the checkout URL."""
    s = _payer(request)
    if isinstance(s, RedirectResponse):
        return s
    v = engine.view(engine.get(pid))
    if v["tenant_id"] != s["tenant_id"]:
        raise HTTPException(403)
    if v["operation"] and v["operation"].get("checkout_url") and v["status"] == "BANK_AUTH":
        return RedirectResponse(v["operation"]["checkout_url"], status_code=303)
    return RedirectResponse(f"/payer/p/{pid}", status_code=303)


@app.get("/payer/settings", response_class=HTMLResponse)
def payer_settings(request: Request, msg: str = ""):
    s = _payer(request)
    if isinstance(s, RedirectResponse):
        return s
    m = store.mandate(s["tenant_id"])
    last = {e["entry_id"]: store.standing_last_use(s["tenant_id"], e["entry_id"]) for e in m.get("standing_list", [])}
    return render("payer_settings.html", **_payer_ctx(s), registry=store.trusted_skus()["registry"], skus=store.trusted_skus()["skus"],
                  card=_card(s["user_id"]), last=last, msg=msg, active="settings")


@app.post("/payer/pause")
async def payer_pause(request: Request):
    s = auth.require(request, "payer")
    await auth.check_csrf(request, s)
    f = await request.form()
    paused = f.get("paused") == "1"
    store.set_paused(s["tenant_id"], paused)
    audit("payer.pause" if paused else "payer.resume", tenant_id=s["tenant_id"], actor=s["user_id"], outcome="ok")
    return RedirectResponse(str(f.get("back") or "/payer/settings"), status_code=303)


@app.post("/payer/standing")
async def payer_standing(request: Request):
    """Simple standing-list editor: change max qty / price ceiling, or remove an entry."""
    s = auth.require(request, "payer")
    await auth.check_csrf(request, s)
    f = await request.form()
    m = store.mandate(s["tenant_id"])
    eid = str(f.get("entry_id"))
    lst = m.get("standing_list", [])
    if f.get("remove") == "1":
        lst = [e for e in lst if e["entry_id"] != eid]
    else:
        for e in lst:
            if e["entry_id"] == eid:
                e["max_qty"] = max(1, min(10, int(f.get("max_qty", e["max_qty"]))))
                e["max_unit_price"] = max(0, min(10000, int(round(float(f.get("max_unit_price_gel", e["max_unit_price"] / 100)) * 100))))
    m["standing_list"] = lst
    store.save_mandate(s["tenant_id"], m)
    audit("payer.standing_list_changed", tenant_id=s["tenant_id"], actor=s["user_id"], outcome="ok", detail={"entry_id": eid, "removed": f.get("remove") == "1"})
    return RedirectResponse("/payer/settings?msg=saved", status_code=303)


@app.post("/payer/card")
async def payer_card(request: Request):
    s = auth.require(request, "payer")
    await auth.check_csrf(request, s)
    f = await request.form()
    if f.get("remove") == "1":
        engine.payments.request("DELETE", f"/internal/enrollments/{s['user_id']}")
        audit("payer.card_removed", tenant_id=s["tenant_id"], actor=s["user_id"], outcome="ok")
        return RedirectResponse("/payer/settings?msg=card_removed", status_code=303)
    try:
        r = engine.payments.post("/internal/enrollments", json={"payer_id": s["user_id"]}, timeout=30)
        d = r.json()
    except Exception as e:  # noqa: BLE001
        return RedirectResponse(f"/payer/settings?msg=payments_unavailable:{str(e)[:60]}", status_code=303)
    audit("payer.card_enrollment_started", tenant_id=s["tenant_id"], actor=s["user_id"], outcome=d.get("status"),
          detail={"note": "1 GEL verification, auto-reversed; excluded from budgets"})
    if d.get("checkout_url"):
        return RedirectResponse(d["checkout_url"], status_code=303)
    return RedirectResponse(f"/payer/settings?msg=enrollment_failed:{r.text[:80]}", status_code=303)


# =================================================================== console (transaction monitor)
def _console_session(request: Request) -> dict | None:
    return auth.session(request, "operator") or auth.session(request, "payer")


@app.get("/console", response_class=HTMLResponse)
def console(request: Request):
    s = _console_session(request)
    if not s:
        return RedirectResponse("/login?role=operator&next=/console", status_code=303)
    return render("console.html", s=s)


@app.get("/console/api/feed")
def console_feed(request: Request, after: int = 0):
    s = _console_session(request)
    if not s:
        raise HTTPException(401)
    if s["role"] == "operator":
        rows = db.all("SELECT * FROM audit WHERE id>? ORDER BY id DESC LIMIT 200", after)
    else:
        rows = db.all("SELECT * FROM audit WHERE id>? AND tenant_id=? ORDER BY id DESC LIMIT 200", after, s["tenant_id"])
    for r in rows:
        r["detail"] = loads(r["detail"])
    return {"events": rows[::-1]}


@app.get("/console/api/summary")
def console_summary(request: Request):
    s = _console_session(request)
    if not s:
        raise HTTPException(401)
    q = "" if s["role"] == "operator" else " WHERE tenant_id=?"
    args = () if s["role"] == "operator" else (s["tenant_id"],)
    ops = db.all("SELECT operation_id,proposal_id,tenant_id,kind,mode,amount,status,decision,claimed,reason,updated_at FROM operations" + q + " ORDER BY created_at DESC LIMIT 30", *args)
    led = db.all("SELECT * FROM ledger" + q + " ORDER BY id DESC LIMIT 40", *args)
    decisions = db.all("SELECT decision, COUNT(*) n FROM proposals" + q + " GROUP BY decision", *args)
    tenants = []
    for t in db.all("SELECT tenant_id FROM mandates"):
        if s["role"] == "operator" or t["tenant_id"] == s["tenant_id"]:
            tenants.append({"tenant_id": t["tenant_id"], **_budget(t["tenant_id"]), "paused": store.mandate(t["tenant_id"])["paused"]})
    return {"operations": ops, "ledger": led, "decisions": decisions, "tenants": tenants}


@app.get("/console/api/proposal/{pid}")
def console_proposal(pid: str, request: Request):
    s = _console_session(request)
    if not s:
        raise HTTPException(401)
    p = engine.get(pid)
    if s["role"] != "operator" and p["tenant_id"] != s["tenant_id"]:
        raise HTTPException(403)
    return engine.view(p)


# =================================================================== agent-facing internal API
def _user_session(request: Request) -> dict:
    """The agent forwards the shopper's own session cookie; tenant/user are derived here, never taken from the agent."""
    s = auth.parse(request.headers.get("X-VeriPay-User-Session"))
    if not s or s["role"] != "shopper":
        raise HTTPException(401, detail={"code": "shopper_session_required", "message": "valid shopper session required"})
    return s


@app.post("/internal/sessions/introspect")
def introspect(body: dict, caller: str = Depends(from_agent)):
    s = auth.parse(body.get("cookie"))
    if not s:
        return {"active": False}
    u = db.one("SELECT user_id,tenant_id,role,name_ka,name_en FROM users WHERE user_id=?", s["user_id"])
    m = store.mandate(s["tenant_id"]) if s["tenant_id"] else None
    return {"active": True, **u, "csrf": auth.csrf_for(s["cookie"]), "persona": m and m["persona"],
            "voice": bool(m and m["shopper"].get("voice"))}


@app.get("/internal/agent/context")
def agent_context(request: Request, caller: str = Depends(from_agent)):
    s = _user_session(request)
    m = store.mandate(s["tenant_id"])
    reg = store.trusted_skus()["registry"]
    b = _budget(s["tenant_id"])
    return {
        "persona": m["persona"], "shopper_name_ka": m["shopper"]["name_ka"], "payer_name_ka": m["payer"]["name_ka"],
        "payer_relation_ka": m["payer"].get("relation_ka"), "tenant_id": s["tenant_id"], "address_version": m["address"]["address_version"],
        "paused": m["paused"], "trusted_shops": [{"merchant_id": x, "name_ka": reg[x]["name_ka"], "type": reg[x]["type"]} for x in m["trusted_merchants"]],
        "favourites": m.get("favourites", []), "allowed_categories": m["policy"]["allowed_categories"],
        "standing_list": [{"sku": e["sku"], "merchant_id": e["merchant_id"], "label_ka": e["label_ka"], "max_qty": e["max_qty"]} for e in m.get("standing_list", [])],
        "budget": {"remaining_gel": b["remaining"] / 100, "order_max_gel": b["order_max"] / 100, "period": b["period_word_ka"],
                   "auto_enabled": b["auto_enabled"]},
    }


class Quoted(Strict):
    quote: dict


class ProposalIn(Strict):
    primary: Quoted
    alternatives: list[Quoted] = Field(default_factory=list, max_length=2)
    shopper_words: str = Field(default="", max_length=500)
    agent_note: str = Field(default="", max_length=500)


@app.post("/internal/agent/proposals")
def agent_propose(body: ProposalIn, request: Request, caller: str = Depends(from_agent)):
    s = _user_session(request)
    return engine.create_proposal(s["tenant_id"], body.primary.model_dump(), [a.model_dump() for a in body.alternatives],
                                  body.shopper_words, body.agent_note)


@app.get("/internal/agent/proposals/{pid}")
def agent_get(pid: str, request: Request, caller: str = Depends(from_agent)):
    s = _user_session(request)
    p = engine.get(pid)
    if p["tenant_id"] != s["tenant_id"]:
        raise HTTPException(403)
    v = engine.view(engine._expire_if_needed(p))
    v.pop("checks", None)
    v.pop("risk", None)
    return v


@app.get("/internal/agent/orders")
def agent_orders(request: Request, caller: str = Depends(from_agent)):
    s = _user_session(request)
    rows = db.all("SELECT * FROM proposals WHERE tenant_id=? ORDER BY created_at DESC LIMIT 10", s["tenant_id"])
    out = []
    for p in rows:
        v = engine.view(p)
        out.append({"proposal_id": v["proposal_id"], "status": v["status"], "status_ka": v["status_ka"],
                    "title_ka": v["quote"]["lines"][0]["title_ka"], "total_gel": v["quote"]["total"] / 100,
                    "created": v["created_at"], "return_case": v["return_case"]})
    return {"orders": out}


@app.post("/internal/agent/proposals/{pid}/cancel")
def agent_cancel(pid: str, request: Request, caller: str = Depends(from_agent)):
    s = _user_session(request)
    return engine.cancel(pid, actor="agent(on behalf of shopper)", tenant_id=s["tenant_id"])


class ReturnIn(Strict):
    proposal_id: str
    reason_code: str = Field(pattern="^(defect|damaged|wrong_item|changed_mind)$")
    shopper_words: str = Field(default="", max_length=300)


@app.post("/internal/agent/returns")
def agent_return(body: ReturnIn, request: Request, caller: str = Depends(from_agent)):
    s = _user_session(request)
    return engine.open_return(s["tenant_id"], body.proposal_id, body.reason_code, body.shopper_words)


class AlertIn(Strict):
    kind: str = Field(max_length=40)
    summary: str = Field(max_length=300)


@app.post("/internal/agent/safety_alert")
def agent_alert(body: AlertIn, request: Request, caller: str = Depends(from_agent)):
    s = _user_session(request)
    return {"delivered": engine.safety_alert(s["tenant_id"], body.kind, body.summary)}


# =================================================================== payments-facing
class ClaimIn(Strict):
    revision_hash: str


@app.post("/internal/operations/{op_id}/claim")
def claim(op_id: str, body: ClaimIn, caller: str = Depends(from_payments)):
    return engine.claim(op_id, body.revision_hash)


@app.post("/internal/payment-events")
def payment_event(ev: dict, caller: str = Depends(from_payments)):
    if not isinstance(ev.get("event_id"), str) or "status" not in ev:
        raise HTTPException(422, detail={"code": "bad_event", "message": "event_id and status required"})
    return engine.on_event(ev)


# =================================================================== lab hooks (gateway only)
@app.post("/lab/reset")
def lab_reset(caller: str = Depends(from_gateway)):
    store.seed()
    return {"ok": True}


@app.post("/lab/invite")
def lab_invite(body: dict, caller: str = Depends(from_gateway)):
    u = db.one("SELECT user_id, role FROM users WHERE user_id=?", body.get("user_id"))
    if not u:
        raise HTTPException(404)
    tok = secrets.token_urlsafe(18)
    db.exec("INSERT INTO invites(token_hash,user_id,created_at) VALUES(?,?,?)", sha256_hex(tok.encode()), u["user_id"], now())
    return {"url": f"/invite/{tok}", "role": u["role"]}


@app.post("/lab/mandate")
def lab_mandate(body: dict, caller: str = Depends(from_gateway)):
    """Scenario presets: e.g. {"tenant_id":"t_nino","paused":true} or {"tenant_id":..., "policy": {...partial}}."""
    tid = body["tenant_id"]
    m = store.mandate(tid)
    if "paused" in body:
        store.set_paused(tid, bool(body["paused"]))
    if "policy" in body:
        m["policy"].update(body["policy"])
        store.save_mandate(tid, m)
    audit("lab.mandate_changed", tenant_id=tid, actor="lab", outcome="ok", detail=body)
    return {"ok": True}


@app.get("/lab/summary")
def lab_summary(caller: str = Depends(from_gateway)):
    return {"tenants": [{"tenant_id": t["tenant_id"], "paused": bool(t["paused"]), **_budget(t["tenant_id"])} for t in db.all("SELECT * FROM mandates")],
            "proposals": db.all("SELECT proposal_id,tenant_id,status,decision,updated_at FROM proposals ORDER BY created_at DESC LIMIT 15")}


@app.post("/lab/attack")
def lab_attack(body: dict, caller: str = Depends(from_gateway)):
    from apps.wall import attacks
    return attacks.run(body.get("kind", ""), body)


PRELOADS = {
    "kettle": ("EE-21473", "m_elit", [("EE-828", "m_elit"), ("ZM-44706", "m_zoommer")], "ჩაიდანი გამიფუჭდა, ახალი მჭირდება, კარგი და დიდი", True),
    "medicine": ("GPC-286", "m_gpc", [], "პარაცეტამოლი გამითავდა", True),
    "overlimit": ("EE-3336", "m_elit", [], "მიკროტალღური ღუმელი მინდა", False),
    "prescription": ("GPC-29692", "m_gpc", [], "ამოქსიცილინი მჭირდება", False),
}


@app.post("/lab/preload")
def lab_preload(body: dict, caller: str = Depends(from_gateway)):
    """Puts a scenario's request into the system as if the agent had proposed it. When `confirm` is set, the shopper's
    button tap is SIMULATED (audited as lab-simulated) so the payer side can be tested without the shopper screen."""
    from apps.wall.attacks import _fresh_quote

    sc = PRELOADS.get(body.get("scenario"))
    if not sc:
        raise HTTPException(404, detail={"code": "unknown_scenario", "message": "no preload for this scenario"})
    sku, mid, alts, words, confirm = sc
    tid = "t_nino"
    v = engine.create_proposal(tid, {"quote": _fresh_quote(tid, sku, mid)}, [{"quote": _fresh_quote(tid, a, am)} for a, am in alts],
                               words, "lab preload")
    if confirm and v["status"] == "AWAITING_SHOPPER_CONFIRMATION":
        audit("lab.simulated_shopper_tap", tenant_id=tid, actor="lab", subject=v["proposal_id"], outcome="simulated")
        v = engine.shopper_confirm(v["proposal_id"], {"tenant_id": tid, "user_id": "nino", "role": "shopper"}, v["authority_hash"])
    return {"proposal_id": v["proposal_id"], "status": v["status"], "decision": v["decision"], "reasons_en": v["reasons_en"]}
