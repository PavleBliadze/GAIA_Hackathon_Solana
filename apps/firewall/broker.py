"""Authenticated, fixed-destination MCP broker with schema pins and safe projections."""
from __future__ import annotations

import json
import re
import time
from collections import defaultdict, deque
from pathlib import Path

from jsonschema import Draft202012Validator
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from apps.wall.screen import rule_flags
from packages.contracts.config import ROOT, ServiceSecrets, public_keys, service_url
from packages.contracts.svc import ServiceClient
from packages.security import SERVICE_HEADER, TOKEN_HEADER, object_hash, verify_envelope
from packages.security.privacy import findings, project

SEC = ServiceSecrets("firewall")
wall = ServiceClient(SEC, "wall", timeout=60)
PINS = ROOT / "apps/firewall/merchant_tools.json"
ID = {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,100}$"}
SCHEMAS = {
    "search_catalog": {"query": {"type": "string", "maxLength": 1000}, "category": {"type": ["string", "null"], "maxLength": 40},
                       "max_delivered_total": {"type": ["integer", "null"], "minimum": 0, "maximum": 5000000}, "limit": {"type": "integer", "minimum": 1, "maximum": 100}},
    "get_product": {"sku": ID},
    "get_checkout": {"checkout_id": ID},
    "create_checkout": {"merchant_id": ID, "buyer_ref": ID, "address_version": ID, "idempotency_key": ID,
                        "items": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "object", "additionalProperties": False,
                                  "properties": {"sku": ID, "quantity": {"type": "integer", "minimum": 1, "maximum": 10}}, "required": ["sku", "quantity"]}}},
}
REQUIRED = {"search_catalog": ["query"], "get_product": ["sku"], "get_checkout": ["checkout_id"], "create_checkout": list(SCHEMAS["create_checkout"])}
_rates: dict[str, deque] = defaultdict(deque)


class Denied(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def validate(tool: str, args: dict) -> None:
    if tool not in SCHEMAS:
        raise Denied("tool_not_allowed")
    schema = {"type": "object", "additionalProperties": False, "properties": SCHEMAS[tool], "required": REQUIRED[tool]}
    if not Draft202012Validator(schema).is_valid(args):
        raise Denied("invalid_tool_arguments")
    if findings(args):
        raise Denied("outbound_private_data")


def rate_limit(user: str) -> None:
    now = time.monotonic()
    q = _rates[user]
    while q and q[0] < now - 60:
        q.popleft()
    if len(q) >= 120:
        raise Denied("tool_rate_limit")
    q.append(now)


def pin_check(tools) -> None:
    actual = {t.name: object_hash({"description": t.description, "inputSchema": t.inputSchema}) for t in tools}
    expected = json.loads(PINS.read_text(encoding="utf-8"))
    if actual != expected:
        raise Denied("mcp_schema_drift")


async def merchant_call(tool: str, args: dict) -> dict:
    validate(tool, args)
    headers = {SERVICE_HEADER: SEC.service, TOKEN_HEADER: SEC.service_token}
    async with streamablehttp_client(service_url("merchant") + "/mcp/", headers=headers, timeout=20) as (r, w, _):
        async with ClientSession(r, w) as session:
            await session.initialize()
            pin_check((await session.list_tools()).tools)
            res = await session.call_tool(tool, args)
    if res.isError:
        raise Denied("merchant_tool_failed")
    if res.structuredContent is not None:
        value = res.structuredContent
        return value["result"] if set(value) == {"result"} else value
    return json.loads(res.content[0].text)


PRODUCT_KEYS = {"sku", "title_ka", "merchant_id", "merchant_name_ka", "category", "delivered_total", "delivery_days", "in_stock", "med_group", "image_url", "attributes"}


def product_view(product: dict) -> dict:
    text = json.dumps({k: product.get(k) for k in ("title_ka", "merchant_name_ka", "attributes")}, ensure_ascii=False)
    if len(text) > 4000 or rule_flags(text) or findings(text):
        raise Denied("merchant_content_quarantined")
    if any(type(product.get(k)) is not int or product[k] < 0 for k in ("delivered_total", "delivery_days")) or type(product.get("in_stock")) is not bool:
        raise Denied("invalid_merchant_output")
    if any(not isinstance(product.get(k), str) or len(product[k]) > 300 for k in ("sku", "title_ka", "merchant_id", "category")):
        raise Denied("invalid_merchant_output")
    view = {k: v for k, v in product.items() if k in PRODUCT_KEYS}
    if view.get("image_url") and not re.fullmatch(r"/media/[A-Za-z0-9_./-]+", view["image_url"]):
        view["image_url"] = None
    return view


def checkout_view(value: dict, tenant: str) -> dict:
    envelope = value["quote"]
    try:
        q = verify_envelope(envelope, public_keys()["merchant"])
        registry = json.loads((ROOT / "secrets/public/merchant_kids.json").read_text(encoding="utf-8"))
        if registry.get(q.get("merchant_id")) != envelope.get("kid"):
            raise Denied("quote_signature_invalid")
    except Denied:
        raise
    except Exception:
        raise Denied("quote_signature_invalid") from None
    if q.get("buyer_ref") != tenant:
        raise Denied("cross_tenant_quote")
    for line in q.get("lines", []):
        title = line.get("title_ka", "")
        if rule_flags(title) or findings(title) or len(title) > 300:
            raise Denied("merchant_content_quarantined")
    return {k: value[k] for k in ("id", "status", "quote", "revision") if k in value}


def emit(session: dict, trace: str, stage: str, decision: str, reason: str, **detail) -> None:
    # Synchronous durable receipt: if the authority cannot record the attempt, do not execute it.
    response = wall.post("/internal/security/events", json={"tenant_id": session["tenant_id"], "trace_id": trace,
                         "stage": stage, "decision": decision, "reason": reason, "detail": project(detail)})
    if response.status_code != 200:
        raise Denied("audit_unavailable")
