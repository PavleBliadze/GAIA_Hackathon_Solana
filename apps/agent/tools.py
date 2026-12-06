"""Agent tools. The agent reaches merchants ONLY over MCP and the Wall ONLY over its agent API.
It has no way to pay, approve, confirm, change address/budget/standing list, or reach arbitrary URLs."""
from __future__ import annotations

import asyncio
import json
import secrets

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from packages.contracts.config import ServiceSecrets, service_url
from packages.contracts.svc import ServiceClient
from packages.security import SERVICE_HEADER, TOKEN_HEADER

SEC = ServiceSecrets("agent")
wall = ServiceClient(SEC, "wall", timeout=60)


class ToolError(Exception):
    pass


# ------------------------------------------------------------------ MCP (merchant)

async def mcp_call(tool: str, args: dict) -> dict:
    headers = {SERVICE_HEADER: SEC.service, TOKEN_HEADER: SEC.service_token}
    async with streamablehttp_client(service_url("merchant") + "/mcp/", headers=headers, timeout=20) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool(tool, args)
    if res.isError:
        txt = " ".join(getattr(c, "text", "") for c in res.content)
        raise ToolError(txt[:300] or "merchant tool error")
    if res.structuredContent is not None:
        sc = res.structuredContent
        return sc["result"] if set(sc) == {"result"} else sc
    return json.loads(res.content[0].text)


# ------------------------------------------------------------------ context per request

class Ctx:
    """Per-turn context: the shopper's own session cookie (forwarded to the Wall, which derives identity)."""

    def __init__(self, cookie: str):
        self.cookie = cookie
        self.events: list[dict] = []      # UI events for the shopper screen
        self._rules: dict | None = None
        self.quotes: dict = {}            # sku -> checkout session (created this conversation)
        self.needs_selection = False     # a related offer is not authority to buy a substitute
        self.related_offers: list[dict] = []

    def wall_get(self, path: str) -> dict:
        r = wall.get(path, headers={"X-VeriPay-User-Session": self.cookie})
        if r.status_code >= 400:
            raise ToolError(f"wall {r.status_code}: {r.text[:300]}")
        return r.json()

    def wall_post(self, path: str, body: dict) -> dict:
        r = wall.post(path, json=body, headers={"X-VeriPay-User-Session": self.cookie})
        if r.status_code >= 400:
            try:
                d = r.json()["detail"]
                raise ToolError(f"{d.get('code')}: {d.get('message')}")
            except (ValueError, KeyError, TypeError):
                raise ToolError(f"wall {r.status_code}: {r.text[:300]}")
        return r.json()

    def rules(self) -> dict:
        if self._rules is None:
            self._rules = self.wall_get("/internal/agent/context")
        return self._rules


def _brief(p: dict) -> dict:
    return {"sku": p["sku"], "title_ka": p["title_ka"], "shop": p.get("merchant_name_ka"), "merchant_id": p["merchant_id"],
            "category": p["category"], "delivered_total_gel": p["delivered_total"] / 100, "delivery_days": p["delivery_days"],
            "in_stock": p["in_stock"], "attributes": p.get("attributes", {}), "med_group": p.get("med_group")}


# ------------------------------------------------------------------ tool implementations

async def t_get_family_rules(ctx: Ctx) -> dict:
    r = ctx.rules()
    return {k: r[k] for k in ("persona", "shopper_name_ka", "payer_name_ka", "payer_relation_ka", "paused", "trusted_shops",
                              "allowed_categories", "standing_list", "budget")}


async def t_search_catalog(ctx: Ctx, query: str, category: str | None = None, max_delivered_total_gel: float | None = None) -> dict:
    rules = ctx.rules()
    # Filter by family before truncating: the cheapest twelve from other shops
    # must not hide a valid result from the family's selected shop.
    args = {"query": query, "limit": 100}
    if category:
        args["category"] = category
    if max_delivered_total_gel is not None:
        args["max_delivered_total"] = int(round(max_delivered_total_gel * 100))
    res = await mcp_call("search_catalog", args)
    items = res.get("results", res) if isinstance(res, dict) else res
    trusted = {s["merchant_id"] for s in rules["trusted_shops"]}
    allowed = set(rules["allowed_categories"])
    eligible = [i for i in items if i["merchant_id"] in trusted and i["category"] in allowed]
    related = [i for i in res.get("related_results", []) if i["merchant_id"] in trusted and i["category"] in allowed and i["in_stock"]] if isinstance(res, dict) else []
    hidden = len(items) - len(eligible)
    available = []
    if not query.strip() or not any(i["in_stock"] for i in eligible):
        if query.strip():
            ctx.needs_selection = True
            inventory = await mcp_call("search_catalog", {"query": "", "limit": 100})
            inventory = inventory.get("results", [])
        else:
            inventory = items
        for cat in sorted(allowed):
            group = [i for i in inventory if i["merchant_id"] in trusted and i["category"] == cat and i["in_stock"]
                     and (max_delivered_total_gel is None or i["delivered_total"] <= round(max_delivered_total_gel * 100))]
            if group:
                available.append({"category": cat, "count": len(group), "examples": [_brief(i) for i in group[:3]]})
    if ctx.needs_selection:
        ctx.related_offers = [_brief(i) for i in eligible if i["in_stock"]] or [_brief(i) for i in related]
    return {"results": [_brief(i) for i in eligible[:8]], "related_results": [_brief(i) for i in related[:6]],
            "available_categories": available, "hidden_untrusted_or_not_allowed": hidden,
            "note": "Only selected shops and allowed categories are listed. Related results are suggestions, NOT exact matches: show with submit_request=false and ask which one they want. Never substitute medicine or claim equivalence. If nothing related is available, name actual available categories/examples and ask what they want to see."}


async def t_get_product(ctx: Ctx, sku: str) -> dict:
    return _brief(await mcp_call("get_product", {"sku": sku}))


async def _quote(ctx: Ctx, sku: str, quantity: int) -> dict:
    key = f"{sku}:{quantity}"
    cs = ctx.quotes.get(key)
    if cs:
        cur = await mcp_call("get_checkout", {"checkout_id": cs["id"]})
        if cur.get("status") == "ready_for_payment":
            ctx.quotes[key] = cur
            return cur
    p = await mcp_call("get_product", {"sku": sku})
    rules = ctx.rules()
    cs = await mcp_call("create_checkout", {"merchant_id": p["merchant_id"], "items": [{"sku": sku, "quantity": quantity}],
                                            "buyer_ref": rules["tenant_id"], "address_version": rules["address_version"],
                                            "idempotency_key": "ag-" + secrets.token_hex(8)})
    ctx.quotes[key] = cs
    return cs


def _quote_view(cs: dict) -> dict:
    q = cs["quote"]["payload"]
    return {"checkout_id": cs["id"], "sku": q["lines"][0]["sku"], "title_ka": q["lines"][0]["title_ka"], "quantity": q["lines"][0]["quantity"],
            "merchant_id": q["merchant_id"], "total_gel": q["total"] / 100, "delivery_fee_gel": q["delivery_fee"] / 100,
            "delivery_date": q["delivery_date"]}


async def t_compare_options(ctx: Ctx, skus: list[str], quantity: int = 1, note_ka: str = "", submit_request: bool = False) -> dict:
    """Quote comparable options; feature the cheapest delivered offer with collapsed alternatives."""
    skus = list(dict.fromkeys(skus))[:3]
    submit_request = submit_request and not ctx.needs_selection
    out, errors = [], []
    for s in skus:
        try:
            cs = await _quote(ctx, s, max(1, min(10, quantity)))
            p = await mcp_call("get_product", {"sku": s})
            v = _quote_view(cs)
            v.update(image_url=p.get("image_url"), shop=p.get("merchant_name_ka"), attributes=p.get("attributes", {}))
            out.append(v)
        except ToolError as e:
            errors.append({"sku": s, "error": str(e)[:120]})
    out.sort(key=lambda x: x["total_gel"])
    if out:
        ctx.events.append({"type": "options", "note_ka": note_ka[:200], "items": out, "submit_request": submit_request,
                           "related": ctx.needs_selection})
    return {"shown_to_shopper": out, "errors": errors,
            "next": "The cheapest matching offer is featured, with alternatives collapsed. If submit_request is true, the browser sends this request; do not call propose_purchase again. Do not claim payment succeeded."}


async def t_propose_purchase(ctx: Ctx, sku: str, quantity: int = 1, alternative_skus: list[str] | None = None,
                             shopper_words: str = "", reason_ka: str = "") -> dict:
    """Send the shopper's chosen item (+ up to 2 alternatives for the payer) to the Wall. The shopper then
    confirms with a button on her screen; the Wall decides AUTO / ASK / DENY."""
    if ctx.needs_selection:
        raise ToolError("The exact requested product was unavailable. Show related offers with compare_options and wait for the shopper to choose; do not propose a substitute.")
    primary = await _quote(ctx, sku, max(1, min(10, quantity)))
    alts = []
    for a in (alternative_skus or [])[:2]:
        if a == sku:
            continue
        try:
            alts.append({"quote": (await _quote(ctx, a, max(1, min(10, quantity))))["quote"]})
        except ToolError:
            pass
    v = ctx.wall_post("/internal/agent/proposals", {"primary": {"quote": primary["quote"]}, "alternatives": alts,
                                                    "shopper_words": shopper_words[:500], "agent_note": reason_ka[:500]})
    ctx.events.append({"type": "proposal", "proposal_id": v["proposal_id"]})
    return {"proposal_id": v["proposal_id"], "status": v["status"], "wall_preview": v["decision"],
            "reasons_ka": v.get("reasons_ka"), "total_gel": v["quote"]["total"] / 100,
            "next": ("The Wall BLOCKED this. Explain the reason simply; do not retry it." if v["status"] == "DENIED"
                     else "A confirmation card is now on her screen. Ask her to press 'დიახ' if it is right. Do not say it is bought.")}


async def t_get_order_status(ctx: Ctx, proposal_id: str) -> dict:
    v = ctx.wall_get(f"/internal/agent/proposals/{proposal_id}")
    return {"proposal_id": proposal_id, "status": v["status"], "status_ka": v["status_ka"], "decision": v["decision"],
            "title_ka": v["quote"]["lines"][0]["title_ka"], "total_gel": v["quote"]["total"] / 100, "reasons_ka": v.get("reasons_ka"),
            "return_case": v.get("return_case")}


async def t_list_orders(ctx: Ctx) -> dict:
    return ctx.wall_get("/internal/agent/orders")


async def t_request_cancellation(ctx: Ctx, proposal_id: str) -> dict:
    try:
        v = ctx.wall_post(f"/internal/agent/proposals/{proposal_id}/cancel", {})
        return {"status": v["status"], "status_ka": v["status_ka"]}
    except ToolError as e:
        return {"error": str(e)}


async def t_open_return(ctx: Ctx, proposal_id: str, reason_code: str, shopper_words: str = "") -> dict:
    v = ctx.wall_post("/internal/agent/returns", {"proposal_id": proposal_id, "reason_code": reason_code, "shopper_words": shopper_words[:300]})
    ctx.events.append({"type": "proposal", "proposal_id": proposal_id})
    return {"status": v["status"], "status_ka": v["status_ka"], "return_case": v.get("return_case"),
            "note": "Refund goes only to the original payment. Say 'refund is being processed' until status is REFUNDED."}


async def t_raise_safety_alert(ctx: Ctx, kind: str, summary: str) -> dict:
    r = ctx.wall_post("/internal/agent/safety_alert", {"kind": kind[:40], "summary": summary[:300]})
    return {"payer_notified": bool(r.get("delivered"))}


TOOLS = {
    "get_family_rules": (t_get_family_rules, "Trusted shops, allowed categories, standing (pre-approved) list, remaining budget, payer name.", {}),
    "search_catalog": (t_search_catalog, "Search the selected shops' catalog snapshots. Include item name and required brand/model/strength. Returns exact matches, separately labeled related offers, and available inventory when there is no match.", {
        "query": {"type": "string"}, "category": {"type": ["string", "null"], "enum": ["kettle", "household", "appliance", "grocery", "medicine", "health_device", "kids", None]},
        "max_delivered_total_gel": {"type": ["number", "null"]}}),
    "get_product": (t_get_product, "Typed details of one product.", {"sku": {"type": "string"}}),
    "compare_options": (t_compare_options, "Get exact signed quotes for up to 3 SKUs and show them to the shopper as cards.", {
        "skus": {"type": "array", "items": {"type": "string"}, "maxItems": 3}, "quantity": {"type": "integer", "minimum": 1, "maximum": 10},
        "note_ka": {"type": "string"}, "submit_request": {"type": "boolean", "description": "True only for a clear purchase request with a sufficiently specific item; false for browsing/comparison."}}),
    "propose_purchase": (t_propose_purchase, "Send the shopper's CHOSEN item to the independent Wall (with up to 2 alternatives for the payer). Only after she clearly chose.", {
        "sku": {"type": "string"}, "quantity": {"type": "integer", "minimum": 1, "maximum": 10},
        "alternative_skus": {"type": "array", "items": {"type": "string"}, "maxItems": 2},
        "shopper_words": {"type": "string", "description": "her own words, verbatim"}, "reason_ka": {"type": "string"}}),
    "get_order_status": (t_get_order_status, "Status of one order/proposal.", {"proposal_id": {"type": "string"}}),
    "list_orders": (t_list_orders, "Recent orders with status.", {}),
    "request_cancellation": (t_request_cancellation, "Ask to cancel an order (works fully only before payment is dispatched).", {"proposal_id": {"type": "string"}}),
    "open_return": (t_open_return, "Open a return for a PAID order. reason_code: defect|damaged|wrong_item|changed_mind.", {
        "proposal_id": {"type": "string"}, "reason_code": {"type": "string", "enum": ["defect", "damaged", "wrong_item", "changed_mind"]},
        "shopper_words": {"type": "string"}}),
    "raise_safety_alert": (t_raise_safety_alert, "Notify the payer about a possible scam (e.g. a caller asking for money/transfer/card codes).", {
        "kind": {"type": "string"}, "summary": {"type": "string"}}),
}

REQUIRED = {"search_catalog": ["query"], "get_product": ["sku"], "compare_options": ["skus"], "propose_purchase": ["sku"],
            "get_order_status": ["proposal_id"], "request_cancellation": ["proposal_id"], "open_return": ["proposal_id", "reason_code"],
            "raise_safety_alert": ["kind", "summary"]}


def openai_tools() -> list[dict]:
    out = []
    for name, (_fn, desc, props) in TOOLS.items():
        out.append({"type": "function", "function": {"name": name, "description": desc, "parameters": {
            "type": "object", "properties": props, "required": REQUIRED.get(name, []), "additionalProperties": False}}})
    return out


async def run_tool(ctx: Ctx, name: str, args: dict) -> dict:
    if name not in TOOLS:
        return {"error": f"unknown tool {name}"}
    fn = TOOLS[name][0]
    allowed = set(TOOLS[name][2])
    args = {k: v for k, v in (args or {}).items() if k in allowed and v is not None}
    try:
        return await fn(ctx, **args)
    except ToolError as e:
        return {"error": str(e)[:300]}
    except Exception as e:  # noqa: BLE001
        return {"error": f"{type(e).__name__}: {str(e)[:200]}"}


def run_sync(coro):
    return asyncio.run(coro)
