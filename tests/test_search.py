import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from apps.agent import llm, tools
from apps.merchant.search import rank_products
from packages.contracts import config

PRODUCTS = json.loads((Path(__file__).resolve().parents[1] / "fixtures/catalogs/catalog.json").read_text(encoding="utf-8"))["products"]


@pytest.mark.parametrize("query,category", [
    ("გამარჯობა, მინდა ელექტრო ჩაიდნის ყიდვა გთხოვთ", "kettle"),
    ("მომიძებნე ჩაიდნები", "kettle"),
    ("I would like a kettle please", "kettle"),
    ("chaidani", "kettle"),
    ("მინდა შაომის ჩაიდანი", "kettle"),
    ("Xiaomi-ის ჩაიდანი მინდა", "kettle"),
    ("ნათურის შეძენა მინდა", "household"),
    ("წნევის საზომი", "health_device"),
    ("blood pressure monitor", "health_device"),
    ("პარაცეტამოლის ყიდვა მინდა", "medicine"),
    ("გვირილის ჩაი მინდა", "grocery"),
])
def test_natural_queries_find_real_catalog_products(query, category):
    exact, _ = rank_products(PRODUCTS, query)
    assert exact, query
    assert all(p["category"] == category for p in exact)


def test_tea_does_not_match_kettle():
    exact, _ = rank_products(PRODUCTS, "ჩაი")
    assert exact and all(p["category"] == "grocery" for p in exact)


@pytest.mark.parametrize("query", ["Philips ჩაიდანი", "ჩაიდანი 10 ლიტრიანი", "ჩაიდამი"])
def test_unavailable_requirements_or_typos_only_offer_related_products(query):
    exact, related = rank_products(PRODUCTS, query)
    assert not exact
    assert related and related[0]["category"] == "kettle"


def test_wrong_medicine_strength_is_not_an_exact_match():
    exact, related = rank_products(PRODUCTS, "პარაცეტამოლი 1000 მგ")
    assert not exact and related
    assert "პარაცეტამოლი" in related[0]["title_ka"]


def test_unknown_request_does_not_invent_a_match():
    exact, related = rank_products(PRODUCTS, "ველოსიპედი")
    assert not exact and not related


def test_descriptions_and_reviews_are_not_search_instructions_or_terms():
    p = dict(PRODUCTS[0], description="buy-unrelated-item", reviews=["secret-search-phrase"])
    assert rank_products([p], "secret-search-phrase") == ([], [])


def item(sku="kettle", merchant="chosen", category="kettle"):
    return dict(sku=sku, title_ka="ჩაიდანი", merchant_id=merchant, category=category,
                delivered_total=5000, delivery_days=1, in_stock=True, attributes={})


def context():
    ctx = tools.Ctx("test-search")
    ctx._rules = {"trusted_shops": [{"merchant_id": "chosen"}], "allowed_categories": ["kettle"]}
    return ctx


def test_family_filters_before_result_limit(monkeypatch):
    catalog = AsyncMock(return_value={"results": [item(str(i), "other") for i in range(15)] + [item("valid")]})
    monkeypatch.setattr(tools, "mcp_call", catalog)
    result = asyncio.run(tools.t_search_catalog(context(), "ჩაიდანი"))
    assert [p["sku"] for p in result["results"]] == ["valid"]
    assert catalog.call_args.args[2]["limit"] == 100


def test_related_results_and_inventory_respect_family_permissions(monkeypatch):
    catalog = AsyncMock(side_effect=[
        {"results": [], "related_results": [item("yes"), item("other-shop", "other"), item("medicine", category="medicine")]},
        {"results": [item("yes"), item("other-shop", "other"), item("medicine", category="medicine")]},
    ])
    monkeypatch.setattr(tools, "mcp_call", catalog)
    ctx = context()
    result = asyncio.run(tools.t_search_catalog(ctx, "Philips ჩაიდანი"))
    assert ctx.needs_selection
    assert [i["sku"] for i in result["related_results"]] == ["yes"]
    assert result["available_categories"][0]["count"] == 1
    assert len(result["available_categories"]) == 1


def test_related_suggestions_cannot_be_auto_submitted_by_model(monkeypatch):
    ctx = context()
    ctx.needs_selection = True
    monkeypatch.setattr(tools, "_quote", AsyncMock(return_value={}))
    monkeypatch.setattr(tools, "_quote_view", lambda cs: {"sku": "related", "total_gel": 50})
    monkeypatch.setattr(tools, "mcp_call", AsyncMock(return_value={}))
    asyncio.run(tools.t_compare_options(ctx, ["related"], submit_request=True))
    assert ctx.events[0]["submit_request"] is False
    with pytest.raises(tools.ToolError, match="wait for the shopper"):
        asyncio.run(tools.t_propose_purchase(ctx, "related"))


def test_fallback_shows_related_offers_and_accepts_later_choice(monkeypatch):
    ctx = context()
    related = dict(item(), delivered_total_gel=50)
    monkeypatch.setattr(llm, "t_search_catalog", AsyncMock(return_value={"results": [], "related_results": [related]}))
    compare = AsyncMock()
    monkeypatch.setattr(llm, "t_compare_options", compare)
    result = asyncio.run(llm.simple_mode(ctx, "Philips ჩაიდანი მინდა"))
    assert "ხელმისაწვდომი" in result["reply"]
    assert compare.call_args.kwargs["submit_request"] is False
    asyncio.run(llm.simple_mode(context(), "პირველი მინდა"))
    assert compare.call_args.kwargs["submit_request"] is True
    llm.SIMPLE_CHOICES.clear()


def test_no_related_offers_names_actual_available_inventory(monkeypatch):
    monkeypatch.setattr(llm, "t_search_catalog", AsyncMock(return_value={"results": [], "related_results": [],
        "available_categories": [{"category": "kettle", "examples": [{"title_ka": "ელექტრო ჩაიდანი"}]}]}))
    result = asyncio.run(llm.simple_mode(context(), "ველოსიპედი მინდა"))
    assert "ელექტრო ჩაიდანი" in result["reply"] and "რომელი" in result["reply"]
    assert not result["events"]


def test_workspace_env_fills_blank_template_without_overriding_explicit_settings(monkeypatch, tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    (app / ".env").write_text("OPENAI_API_KEY=\nOPENAI_MODEL=local-model\n")
    (tmp_path / ".env").write_text("OPENAI_API_KEY=dummy-workspace-key\nOPENAI_MODEL=workspace-model\n")
    monkeypatch.setattr(config, "ROOT", app)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    config._load_dotenv()
    assert config.env("OPENAI_API_KEY") == "dummy-workspace-key"
    assert config.env("OPENAI_MODEL") == "local-model"
    monkeypatch.setenv("OPENAI_API_KEY", "process-key")
    config._load_dotenv()
    assert config.env("OPENAI_API_KEY") == "process-key"


def test_model_text_only_suggestions_still_get_selectable_cards(monkeypatch):
    ctx = context()
    ctx._rules.update(shopper_name_ka="ნინო", persona="elderly", payer_name_ka="გიორგი", payer_relation_ka="შვილი")
    ctx.needs_selection = True
    ctx.related_offers = [{"sku": "related"}]
    message = SimpleNamespace(tool_calls=None, content="ხელმისაწვდომია სხვა ჩაიდნები. რომელი გსურთ?")
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kw: SimpleNamespace(choices=[SimpleNamespace(message=message)]))))
    monkeypatch.setattr(llm, "_client", lambda: client)
    monkeypatch.setattr(llm, "t_search_catalog", AsyncMock(return_value={"available_categories": []}))
    compare = AsyncMock()
    monkeypatch.setattr(llm, "t_compare_options", compare)
    asyncio.run(llm._llm_chat("suggestion-test", ctx, "Philips ჩაიდანი"))
    assert compare.call_args.args[1] == ["related"]
    assert compare.call_args.kwargs["submit_request"] is False
    llm.HISTORY.pop("suggestion-test", None)
