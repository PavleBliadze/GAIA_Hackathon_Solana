"""Admin app (card owner): first-run welcome (test ID, shops, categories, limits), then purchase requests.

Served at /admin through the gateway. State is wiped on every system start (scripts/run_all.py resets the
databases), so the welcome flow appears again on each run."""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from apps.wall import auth, engine, store
from apps.wall.engine import WallError
from apps.wall.store import audit, db

router = APIRouter()
HERE = Path(__file__).parent
TENANT = "t_nino"          # the family this demo onboards

CATEGORY_KA = {
    "kettle": "ელექტრო ჩაიდნები", "household": "სახლის ნივთები", "appliance": "საყოფაცხოვრებო ტექნიკა", "grocery": "სურსათი და სასმელები",
    "medicine": "ურეცეპტო მედიკამენტები", "health_device": "ჯანმრთელობის მოწყობილობები", "kids": "საბავშვო ნივთები",
}
CATEGORY_HELP = {
    "kettle": "ელექტრო ჩაიდნები და წყლის გამაცხელებლები",
    "household": "ნათურები და სახლის ყოველდღიური ნივთები",
    "appliance": "სამზარეულოსა და სახლის ტექნიკა, ჩაიდნების გარდა",
    "grocery": "ჩაი და სხვა საკვები პროდუქტები",
    "medicine": "მხოლოდ ურეცეპტო პროდუქტები; ავტომატურად — მხოლოდ მუდმივი სიიდან",
    "health_device": "თერმომეტრები და ჯანმრთელობის საზომი მოწყობილობები",
    "kids": "ბავშვის მოვლისა და ჰიგიენის ნივთები",
}
CHECK_KA = {
    1: "სესია და ოჯახი", 2: "მონაცემების ფორმატი", 3: "მაღაზიის ხელმოწერა", 4: "მიმღები, მისამართი და ფასი",
    5: "კატეგორია", 6: "ლიმიტები და აკრძალვები", 7: "განმეორება და რისკი", 8: "User-მა თავად აირჩია",
    9: "ნებართვა", 10: "თანხის დაჯავშნა",
}
IMG = {x["sku"]: "/media/" + x["image"] for x in
       __import__("json").loads((store.FIXTURES / "catalogs/catalog.json").read_text(encoding="utf-8"))["products"]}


def _onboarded(m: dict) -> bool:
    return bool(m.get("onboarded", True))


def _settings(m: dict) -> dict:
    pol = m["policy"]
    reg = store.trusted_skus()["registry"]
    return {
        "categories": [{"key": k, "label": v, "description": CATEGORY_HELP[k], "on": k in pol["allowed_categories"]} for k, v in CATEGORY_KA.items()],
        "shops": [{"id": mid, "name": r["name_ka"], "on": mid in m["trusted_merchants"]} for mid, r in reg.items()],
        "limits": {"order": pol["hard_order_max"] // 100, "month": pol["hard_period_max"] // 100, "auto": pol["auto_order_max"] // 100,
                   "auto_daily": pol["auto_daily_max"] // 100},
        "category_limits": {k: v // 100 for k, v in pol.get("category_order_limits", {}).items()},
    }


def _apply(m: dict, categories: list[str], shops: list[str], limits: dict, category_limits: dict | None = None) -> dict:
    reg = store.trusted_skus()["registry"]
    cats = [c for c in dict.fromkeys(categories) if c in CATEGORY_KA]
    shops = [s for s in dict.fromkeys(shops) if s in reg]
    order, month, auto = int(limits["order"]), int(limits["month"]), int(limits["auto"])
    if not (1 <= order <= 5000 and 1 <= month <= 50000 and 0 <= auto <= 1000):
        raise WallError("bad_limits", "ლიმიტები დასაშვებ ფარგლებს გარეთაა", 400)
    if order > month:
        raise WallError("bad_limits", "ერთი შეკვეთის ლიმიტი თვის ლიმიტზე მეტი ვერ იქნება", 400)
    daily = limits.get("auto_daily")
    if daily is None:
        daily = max(auto, m["policy"].get("auto_daily_max", auto * 100) // 100)
    if auto > order or not (auto <= daily <= 50000):
        raise WallError("bad_limits", "ავტომატური ლიმიტი შეკვეთის ლიმიტს არ უნდა აღემატებოდეს; დღიური — ავტომატურზე ნაკლები არ უნდა იყოს", 400)
    if category_limits is not None:
        if any(k not in CATEGORY_KA or type(v) is not int or not 1 <= v <= order for k, v in category_limits.items()):
            raise WallError("bad_category_limits", "კატეგორიის ლიმიტი უნდა იყოს 1 ლარიდან ერთი შეკვეთის საერთო ლიმიტამდე", 400)
        m["policy"]["category_order_limits"] = {k: v * 100 for k, v in category_limits.items() if k in cats}
    pol = m["policy"]
    pol.update(allowed_categories=cats, medicine_allowed="medicine" in cats, hard_order_max=order * 100,
               hard_period="month", hard_period_max=month * 100, auto_order_max=auto * 100,
               auto_daily_max=daily * 100, auto_enabled=auto > 0)
    m["trusted_merchants"] = shops
    return m


def _request_view(v: dict) -> dict:
    """Shape a proposal for the admin card: main product, alternatives as shop tiles, the Wall's checks."""
    q = v["quote"]
    shops = store.trusted_skus()["registry"]

    def prod(quote: dict) -> dict:
        ln = quote["lines"][0]
        return {"sku": ln["sku"], "name": ln["title_ka"] + (f" × {ln['quantity']}" if ln["quantity"] > 1 else ""),
                "shop": shops.get(quote["merchant_id"], {}).get("name_ka", ""), "when": quote["delivery_date"],
                "price": quote["total"] / 100, "img": IMG.get(ln["sku"], "/static/icon.svg")}

    checks = [{"n": c["n"], "result": c["result"], "label": CHECK_KA.get(c["n"], c["name"])} for c in sorted(v["checks"], key=lambda c: c["n"])]
    alts = []
    if v["status"] == "AWAITING_PAYER_APPROVAL":
        alts = [dict(prod(a["quote"]), index=a["index"], authority_hash=a["authority_hash"]) for a in v["alternatives"] if a["eligible"]]
    op = v["operation"] or {}
    return {
        "id": v["proposal_id"], "status": v["status"], "status_ka": v["status_ka"], "words": v["shopper_words"],
        "decision": v["decision"], "reasons": v["reasons_ka"] or [], "main": prod(q), "authority_hash": v["authority_hash"],
        "alternatives": alts, "checks": checks, "created_at": v["created_at"], "updated_at": v["updated_at"],
        "checkout_url": op.get("checkout_url") if v["status"] == "BANK_AUTH" else None,
        "risk": any(x.get("flags") for x in v["risk"]),
    }


def _state_for(s: dict | None) -> dict:
    m = store.mandate(TENANT)
    if not _onboarded(m):
        return {"onboarded": False, **_settings(m)}
    if not s:
        return JSONResponse({"onboarded": True, "logged_in": False}, status_code=401)
    m = store.mandate(s["tenant_id"])
    rows = db.all("SELECT * FROM proposals WHERE tenant_id=? ORDER BY created_at DESC LIMIT 20", s["tenant_id"])
    vs = [engine.view(engine._expire_if_needed(p), for_role="payer") for p in rows]
    vs = [v for v in vs if v["status"] not in ("AWAITING_SHOPPER_CONFIRMATION",)]
    pol = m["policy"]
    pk = store.period_key("month")
    try:
        r = engine.payments.get(f"/internal/enrollments/{s['user_id']}")
        card = r.json().get("status", "NONE") if r.status_code == 200 else "NONE"
    except Exception:  # noqa: BLE001
        card = "UNAVAILABLE"
    return {
        "onboarded": True, "logged_in": True, "csrf": s["csrf"], **_settings(m),
        "spent": store.spent(s["tenant_id"], pk) / 100, "paused": m["paused"], "card": card,
        "requests": [_request_view(v) for v in vs],
    }


@router.get("/admin", response_class=HTMLResponse)
def admin_page():
    return HTMLResponse((HERE / "admin.html").read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


@router.get("/admin/api/state")
def admin_state(request: Request):
    return _state_for(auth.session(request, "payer"))


class IdCard(BaseModel):
    model_config = ConfigDict(extra="forbid")
    first_name: str = Field(min_length=2, max_length=40)
    last_name: str = Field(min_length=2, max_length=40)
    personal_no: str = Field(min_length=11, max_length=11)
    birth_date: str = Field(min_length=10, max_length=10)


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    order: int
    month: int
    auto: int
    auto_daily: int | None = None


class SetupBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id_card: IdCard
    categories: list[str] = Field(max_length=20)
    shops: list[str] = Field(max_length=20)
    limits: Limits
    category_limits: dict[str, int] = Field(default_factory=dict)


def _require_json(request: Request) -> None:
    # A cross-site form cannot send application/json without a CORS preflight, which we never allow.
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(415, detail={"code": "json_required", "message": "JSON body required"})


@router.post("/admin/api/setup")
def admin_setup(body: SetupBody, request: Request):
    """First-run registration. Only possible while the family is not yet set up (i.e. once per system start)."""
    _require_json(request)
    card = body.id_card
    if not re.fullmatch(r"\d{11}", card.personal_no):
        raise WallError("bad_id", "პირადი ნომერი 11 ციფრი უნდა იყოს", 400)
    try:
        born = date.fromisoformat(card.birth_date)
    except ValueError:
        raise WallError("bad_id", "დაბადების თარიღი არასწორია", 400) from None
    today = date.today()
    age = today.year - born.year - ((today.month, today.day) < (born.month, born.day))
    if not 18 <= age <= 120:
        raise WallError("bad_id", "ბარათის მფლობელი სრულწლოვანი უნდა იყოს", 400)
    if not body.shops or not body.categories:
        raise WallError("bad_setup", "აირჩიეთ მინიმუმ ერთი მაღაზია და ერთი კატეგორია", 400)
    with engine.LOCK:
        m = store.mandate(TENANT)
        if _onboarded(m):
            raise WallError("already_set_up", "უკვე დარეგისტრირებულია. სისტემის ხელახლა გაშვება ყველაფერს ასუფთავებს.", 409)
        m = _apply(m, body.categories, body.shops, body.limits.model_dump(), body.category_limits)
        m["onboarded"] = True
        m["payer"]["id_card"] = {"name": f"{card.first_name} {card.last_name}", "personal_no_last4": card.personal_no[-4:],
                                 "verified": "format_only_synthetic"}
        store.save_mandate(TENANT, m)
    audit("admin.registered", tenant_id=TENANT, actor=m["payer"]["user_id"], outcome="ok",
          detail={"id_last4": card.personal_no[-4:], "shops": body.shops, "categories": body.categories, **body.limits.model_dump()})
    u = db.one("SELECT * FROM users WHERE user_id=?", m["payer"]["user_id"])
    name, val = auth.issue(u)
    r = JSONResponse({"ok": True})
    r.set_cookie(name, val, httponly=True, samesite="lax", max_age=auth.TTL, path="/")
    return r


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    categories: list[str] = Field(max_length=20)
    shops: list[str] = Field(max_length=20)
    limits: Limits
    category_limits: dict[str, int] | None = None


async def _payer(request: Request) -> dict:
    s = auth.require(request, "payer")
    await auth.check_csrf(request, s)
    return s


@router.post("/admin/api/settings")
async def admin_settings(body: SettingsBody, request: Request):
    s = await _payer(request)
    with engine.LOCK:
        m = _apply(store.mandate(s["tenant_id"]), body.categories, body.shops, body.limits.model_dump(), body.category_limits)
        store.save_mandate(s["tenant_id"], m)
    audit("admin.settings_changed", tenant_id=s["tenant_id"], actor=s["user_id"], outcome="ok",
          detail={"shops": body.shops, "categories": body.categories, **body.limits.model_dump()})
    return _state_for(s)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    authority_hash: str | None = None
    alt_index: int | None = None


@router.post("/admin/api/p/{pid}/approve")
async def admin_approve(pid: str, body: Decision, request: Request):
    """Approve the shown product. If the admin picked an alternative, that alternative is approved and
    sent to the User to accept (both consents must cover the same exact revision)."""
    s = await _payer(request)
    if body.alt_index is None:
        engine.payer_approve(pid, s, str(body.authority_hash))
    else:
        engine.payer_suggest(pid, s, int(body.alt_index), str(body.authority_hash))
    return _request_view(engine.view(engine.get(pid), for_role="payer"))


@router.post("/admin/api/p/{pid}/decline")
async def admin_decline(pid: str, request: Request):
    s = await _payer(request)
    engine.payer_decline(pid, s)
    return _request_view(engine.view(engine.get(pid), for_role="payer"))


@router.post("/admin/api/card")
async def admin_card(request: Request):
    """Save a test card (Flitt sandbox verification, auto-reversed) so standing-list items can go automatically."""
    s = await _payer(request)
    r = engine.payments.post("/internal/enrollments", json={"payer_id": s["user_id"]}, timeout=30)
    d = r.json()
    audit("payer.card_enrollment_started", tenant_id=s["tenant_id"], actor=s["user_id"], outcome=d.get("status"))
    if not d.get("checkout_url"):
        raise WallError("card_failed", "ბარათის დამატება ვერ მოხერხდა", 502)
    return {"checkout_url": d["checkout_url"]}
