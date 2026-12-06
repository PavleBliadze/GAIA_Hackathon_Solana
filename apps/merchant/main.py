"""Fictional storefronts, ACP imitation, and authenticated MCP on port 8102."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Body, Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.fastmcp import FastMCP
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Receive, Scope, Send

from packages.contracts.config import ROOT, ServiceSecrets, db_path
from packages.contracts.svc import service_guard

from .models import (
    CompleteCheckout, CreateCheckout, InjectionChange, Item, ProductChange,
    ReturnRequest, UpdateCheckout,
)
from .service import MerchantService


SEC = ServiceSecrets("merchant")
CALLERS = {"firewall", "wall", "gateway"}
IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key")]


class OptionalImageFiles(StaticFiles):
    async def check_config(self) -> None:
        # The integrator may add the SVG directory after service startup.
        if Path(self.directory).exists():
            await super().check_config()


class MCPServiceAuth:
    """Check every MCP transport request before it reaches the mounted app."""

    def __init__(self, app: ASGIApp, secrets: ServiceSecrets):
        self.app = app
        self.guard = service_guard(secrets, CALLERS)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] == "http" and (path == "/mcp" or path.startswith("/mcp/")):
            try:
                self.guard(Request(scope))
            except HTTPException as exc:
                await JSONResponse({"detail": {"code": "service_auth_failed", "message": str(exc.detail)}},
                                   status_code=exc.status_code)(scope, receive, send)
                return
            # Accept the contract's exact /mcp URL without a redirect on POST.
            if path == "/mcp":
                scope = dict(scope, path="/mcp/", raw_path=b"/mcp/")
        await self.app(scope, receive, send)


def create_app(database_path: Path | str | None = None, secrets: ServiceSecrets | None = None) -> FastAPI:
    secrets = secrets or SEC
    mcp = FastMCP("VeriPay merchant sandbox", streamable_http_path="/", stateless_http=True, json_response=True)
    mcp_app = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.merchant = MerchantService(database_path if database_path is not None else db_path("merchant"), secrets)
        async with mcp.session_manager.run():
            yield

    app = FastAPI(title="VeriPay fictional merchant sandbox", lifespan=lifespan)
    app.state.mcp = mcp
    app.add_middleware(MCPServiceAuth, secrets=secrets)
    everyone = [Depends(service_guard(secrets, CALLERS))]
    wall = [Depends(service_guard(secrets, {"wall"}))]
    gateway = [Depends(service_guard(secrets, {"gateway"}))]

    def service() -> MerchantService:
        return app.state.merchant

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        detail = exc.detail if isinstance(exc.detail, dict) else {
            "code": "service_auth_failed" if exc.status_code == 401 else "http_error", "message": str(exc.detail)}
        return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        return JSONResponse({"detail": {"code": "invalid_request", "message": "Request fields are missing or invalid"}},
                            status_code=422)

    def http_result(result: tuple[dict, int]) -> JSONResponse:
        body, status = result
        return JSONResponse(body, status_code=status)

    def tool_result(result: tuple[dict, int]) -> dict:
        body, status = result
        if status >= 400:
            raise ValueError(f"{body['detail']['code']}: {body['detail']['message']}")
        return body

    @app.get("/health")
    def health():
        return {"ok": True, "service": "merchant"}

    @app.get("/catalog/search", dependencies=everyone)
    def search(q: str = "", category: str | None = None, merchant_id: str | None = None,
               max_delivered_total: Annotated[int | None, Query(ge=0)] = None,
               limit: Annotated[int, Query(ge=1, le=100)] = 10):
        return service().search(q, category, merchant_id, max_delivered_total, limit)

    @app.get("/catalog/products/{sku}", dependencies=everyone)
    def product(sku: str):
        return service().product_view(service().product(sku))

    @app.get("/catalog/products/{sku}/quarantined", dependencies=wall)
    def quarantined(sku: str):
        return service().quarantined(sku)

    @app.get("/catalog/merchants", dependencies=everyone)
    def merchants():
        return service().list_merchants()

    @app.post("/acp/checkout_sessions", dependencies=everyone, status_code=201)
    def create_checkout(body: CreateCheckout, idempotency_key: IdempotencyKey = None):
        return http_result(service().create_checkout(body, idempotency_key))

    @app.get("/acp/checkout_sessions/{checkout_id}", dependencies=everyone)
    def get_checkout(checkout_id: str):
        return service().get_checkout(checkout_id)

    @app.post("/acp/checkout_sessions/{checkout_id}", dependencies=everyone)
    def update_checkout(checkout_id: str, body: UpdateCheckout, idempotency_key: IdempotencyKey = None):
        return http_result(service().update_checkout(checkout_id, body, idempotency_key))

    @app.post("/acp/checkout_sessions/{checkout_id}/complete", dependencies=everyone)
    def complete_checkout(checkout_id: str, body: CompleteCheckout | None = None, idempotency_key: IdempotencyKey = None):
        return http_result(service().complete(checkout_id, body.model_dump() if body else {}, idempotency_key))

    @app.post("/acp/checkout_sessions/{checkout_id}/cancel", dependencies=everyone)
    def cancel_checkout(checkout_id: str, body: Annotated[dict | None, Body()] = None, idempotency_key: IdempotencyKey = None):
        return http_result(service().cancel(checkout_id, body or {}, idempotency_key))

    @app.post("/lab/reset", dependencies=gateway)
    def reset():
        return service().reset()

    @app.post("/lab/product", dependencies=gateway)
    def change_product(body: ProductChange):
        return service().change_product(body)

    @app.post("/lab/inject", dependencies=gateway)
    def inject(body: InjectionChange):
        return service().inject(body.sku, body.enabled)

    @app.post("/returns", dependencies=wall)
    def create_return(body: ReturnRequest):
        return service().create_return(body)

    @app.get("/returns/{case_id}", dependencies=wall)
    def get_return(case_id: str):
        return service().get_return(case_id)

    @mcp.tool()
    def search_catalog(query: str, category: str | None = None, max_delivered_total: int | None = None,
                       limit: int = 8) -> dict:
        """Search typed catalog fields; merchant descriptions and reviews are quarantined."""
        if not 1 <= limit <= 100 or (max_delivered_total is not None and max_delivered_total < 0):
            raise ValueError("invalid_request: invalid search limits")
        return service().search(query, category=category, max_delivered_total=max_delivered_total, limit=limit)

    @mcp.tool()
    def get_product(sku: str) -> dict:
        """Get a typed ProductView by SKU."""
        return product(sku)

    @mcp.tool()
    def list_merchants() -> dict:
        """List the fictional sandbox storefronts."""
        return {"merchants": service().list_merchants()}

    @mcp.tool(name="create_checkout")
    def mcp_create_checkout(merchant_id: str, items: list[Item], buyer_ref: str,
                            address_version: str, idempotency_key: str) -> dict:
        """Create a checkout with an immutable signed quote; does not pay."""
        body = CreateCheckout(merchant_id=merchant_id, items=items, buyer_ref=buyer_ref, address_version=address_version)
        return tool_result(service().create_checkout(body, idempotency_key))

    @mcp.tool(name="update_checkout")
    def mcp_update_checkout(checkout_id: str, items: list[Item], idempotency_key: str) -> dict:
        """Replace checkout items and issue a new signed quote revision."""
        return tool_result(service().update_checkout(checkout_id, UpdateCheckout(items=items), idempotency_key))

    @mcp.tool(name="get_checkout")
    def mcp_get_checkout(checkout_id: str) -> dict:
        """Get the current checkout status and signed quote."""
        return service().get_checkout(checkout_id)

    app.mount("/mcp", mcp_app)
    app.mount("/media", OptionalImageFiles(directory=ROOT / "fixtures/catalogs/images", check_dir=False))
    return app


app = create_app()
