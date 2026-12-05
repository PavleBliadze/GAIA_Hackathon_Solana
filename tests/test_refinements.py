"""Regression coverage for recommendations, request amendments and configurable limits."""
import asyncio
import copy
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.agent import llm
from apps.agent.tools import Ctx
from apps.wall import admin, engine, store
from packages.contracts.db import DB
from tests.policy.test_policy import PERSONAS, quote, run


@pytest.mark.parametrize("message,question", [
    ("გამარჯობა მედიკამენტების ყიდვა მინდა", "რომელი მედიკამენტის"),
    ("წამალი მინდა", "რომელი მედიკამენტის"),
    ("სახლისთვის რაღაც მინდა", "რა ნივთი"),
    ("გამარჯობა", "რისი ყიდვა"),
    ("მადლობა", "სიამოვნებით"),
])
def test_broad_requests_clarify_without_search(monkeypatch, message, question):
    search = AsyncMock()
    monkeypatch.setattr(llm, "t_search_catalog", search)
    result = asyncio.run(llm.simple_mode(Ctx("test"), message))
    assert question in result["reply"] and not result["events"]
    search.assert_not_called()


@pytest.mark.parametrize("message,submit", [("ჩაიდანი მინდა", True), ("მაჩვენე ჩაიდანი", False), ("რა ღირს ჩაიდანი", False)])
def test_recommend_cheapest_and_distinguish_browsing(monkeypatch, message, submit):
    items = [dict(sku=sku, merchant_id="m", in_stock=True, category="kettle", title_ka="ჩაიდანი", delivered_total_gel=price, delivery_days=days)
             for sku, price, days in [("expensive", 60, 1), ("cheap", 40, 2), ("middle", 50, 1)]]
    monkeypatch.setattr(llm, "t_search_catalog", AsyncMock(return_value={"results": items}))
    compare = AsyncMock()
    monkeypatch.setattr(llm, "t_compare_options", compare)
    asyncio.run(llm.simple_mode(Ctx("test"), message))
    assert compare.call_args.args[1] == ["cheap", "middle", "expensive"]
    assert compare.call_args.kwargs["submit_request"] is submit


def test_out_of_stock_has_no_purchase_event(monkeypatch):
    monkeypatch.setattr(llm, "t_search_catalog", AsyncMock(return_value={"results": [{"in_stock": False}]}))
    result = asyncio.run(llm.simple_mode(Ctx("test"), "ჩაიდანი"))
    assert "ხელმისაწვდომი" in result["reply"] and not result["events"]


def test_category_cap_includes_delivery_and_does_not_weaken_global_limit():
    m = copy.deepcopy(PERSONAS["t_nino"])
    m["policy"]["category_order_limits"] = {"medicine": 700}
    assert run(quote(), mandate=m).deny_code == "category_order_limit"
    m["policy"]["category_order_limits"]["medicine"] = 750
    assert run(quote(), mandate=m).decision == "AUTO"
    m["policy"]["hard_order_max"] = 700
    assert run(quote(), mandate=m).deny_code == "hard_order_limit"


def test_settings_roundtrip_preserves_explicit_daily_and_category_limits():
    m = copy.deepcopy(PERSONAS["t_nino"])
    changed = admin._apply(m, ["medicine"], m["trusted_merchants"],
                           {"order": 100, "month": 300, "auto": 30, "auto_daily": 35}, {"medicine": 50})
    state = admin._settings(changed)
    assert state["limits"]["auto_daily"] == 35
    assert state["category_limits"] == {"medicine": 50}
    assert changed["policy"]["auto_daily_max"] == 3500


@pytest.mark.parametrize("limits,category", [
    ({"order": 500, "month": 300, "auto": 40}, {}),
    ({"order": 30, "month": 300, "auto": 40}, {}),
    ({"order": 100, "month": 300, "auto": 40, "auto_daily": 30}, {}),
    ({"order": 100, "month": 300, "auto": 40}, {"medicine": 101}),
])
def test_invalid_limits_are_rejected_without_silent_clamping(limits, category):
    m = copy.deepcopy(PERSONAS["t_nino"])
    with pytest.raises(engine.WallError):
        admin._apply(m, ["medicine"], m["trusted_merchants"], limits, category)


@pytest.fixture
def pending_request(monkeypatch, tmp_path):
    database = DB(tmp_path / "wall.db", store.SCHEMA)
    monkeypatch.setattr(engine, "db", database)
    monkeypatch.setattr(store, "db", database)
    monkeypatch.setattr(engine, "now", lambda: 1800000000)
    monkeypatch.setattr(engine, "audit", lambda *a, **kw: None)
    monkeypatch.setattr(engine, "risk_for", lambda q: ([], []))
    monkeypatch.setattr(engine, "authority_hash", lambda tid, q: q["checkout_id"])
    monkeypatch.setattr(engine, "build_inputs", lambda tid, env, **kw: (SimpleNamespace(risk_flags=[]), env["payload"]))
    monkeypatch.setattr(engine, "evaluate", lambda inp: SimpleNamespace(decision="ASK"))
    # Inspect persisted consent at the decision boundary without creating a payment.
    monkeypatch.setattr(engine, "_decide_after_consent", lambda pid, actor: engine.get(pid))
    original = {"quote": {"payload": quote(checkout_id="original")}}
    alt = {"quote": {"payload": quote(checkout_id="alternative")}, "eligible": True, "authority_hash": "alternative"}
    database.exec("""INSERT INTO proposals(proposal_id,tenant_id,status,primary_doc,alternatives,authority_hash,
                     shopper_confirmed,payer_approved,updated_at) VALUES(?,?,?,?,?,?,?,?,?)""",
                  "p", "t_nino", "AWAITING_PAYER_APPROVAL", json.dumps(original), json.dumps([alt]),
                  "original", "original", "original", 0)
    return database, {"tenant_id": "t_nino", "user_id": "nino", "role": "shopper"}


def test_alternative_replaces_same_request_and_invalidates_old_approval(pending_request):
    database, session = pending_request
    result = engine.shopper_change_option("p", session, 0, "alternative", "original")
    assert result["proposal_id"] == "p" and result["payer_approved"] is None
    assert result["authority_hash"] == result["shopper_confirmed"] == "alternative"
    assert json.loads(result["alternatives"])[0]["quote"]["payload"]["checkout_id"] == "original"
    assert database.one("SELECT COUNT(*) AS n FROM proposals")["n"] == 1
    # Switching back uses fresh consent and still creates no duplicate request.
    result = engine.shopper_change_option("p", session, 0, "original", "alternative")
    assert result["authority_hash"] == "original"


@pytest.mark.parametrize("status", ["PAYMENT_PENDING", "BANK_AUTH", "PAID", "AWAITING_SHOPPER_ACCEPTANCE"])
def test_cannot_replace_after_approval_or_during_payer_suggestion(pending_request, status):
    database, session = pending_request
    database.exec("UPDATE proposals SET status=? WHERE proposal_id='p'", status)
    with pytest.raises(engine.WallError, match="ამ ეტაპზე"):
        engine.shopper_change_option("p", session, 0, "alternative", "original")


@pytest.mark.parametrize("change", ["role", "family", "stale", "stale_alternative"])
def test_alternative_requires_owner_and_exact_revision(pending_request, change):
    _, session = pending_request
    if change == "role": session["role"] = "payer"
    if change == "family": session["tenant_id"] = "other"
    with pytest.raises(engine.WallError):
        engine.shopper_change_option("p", session, 0, "wrong" if change == "stale_alternative" else "alternative",
                                     "wrong" if change == "stale" else "original")
