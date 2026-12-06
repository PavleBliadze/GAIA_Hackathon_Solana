"""Payments HTTP interface (port 8104)."""
from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field

from packages.contracts.config import ServiceSecrets, db_path, public_keys
from packages.contracts.svc import ServiceClient, service_guard

from .flitt import FlittClient
from .reconciler import run
from .service import Payments, fail
from .store import Store


class Body(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class GrantBody(Body):
    grant: dict


class EnrollmentBody(Body):
    payer_id: str = Field(min_length=1, max_length=200)


class ResetBody(Body):
    force: bool = False


class FaultBody(Body):
    timeout_next_dispatch: bool


def create_app(*, service: Payments | None = None, secrets=None) -> FastAPI:
    sec = secrets or ServiceSecrets("payments")
    @asynccontextmanager
    async def lifespan(app):
        nonlocal service
        if service is None:
            service = Payments(Store(db_path("payments")), FlittClient(sec.json("flitt.json")),
                               ServiceClient(sec, "wall"), public_keys()["wall"])
        app.state.payments = service
        service.rail.guard()
        stop = asyncio.Event()
        task = None
        if os.getenv("OJK_RECONCILER", "1") != "0":
            task = asyncio.create_task(run(service, stop))
        app.state.reconciler_task = task
        try:
            yield
        finally:
            stop.set()
            if task:
                await task

    app = FastAPI(title="VeriPay sandbox payments", lifespan=lifespan)
    app.state.payments = service
    wall = [Depends(service_guard(sec, {"wall"}))]
    gateway = [Depends(service_guard(sec, {"gateway"}))]

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "request_rejected", "message": str(exc.detail)}
        return JSONResponse({"detail": detail}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        return JSONResponse({"detail": {"code": "invalid_request", "message": "Request fields are invalid"}}, status_code=422)

    @app.get("/health")
    def health():
        return {"ok": True, "service": "payments"}

    @app.post("/internal/operations", dependencies=wall)
    def create_operation(body: GrantBody):
        return service.create_operation(body.grant)

    @app.get("/internal/operations/{operation_id}", dependencies=wall)
    def get_operation(operation_id: str):
        return service.operation_view(service.require("operation", operation_id))

    @app.post("/internal/operations/{operation_id}/refresh", dependencies=wall)
    def refresh_operation(operation_id: str):
        return service.refresh_operation(operation_id)

    @app.post("/internal/refunds", dependencies=wall)
    def create_refund(body: GrantBody):
        return service.create_refund(body.grant)

    @app.get("/internal/refunds/{refund_id}", dependencies=wall)
    def get_refund(refund_id: str):
        return service.refund_view(service.require("refund", refund_id))

    @app.post("/internal/enrollments", dependencies=wall)
    def create_enrollment(body: EnrollmentBody):
        return service.create_enrollment(body.payer_id)

    @app.get("/internal/enrollments/{payer_id}", dependencies=wall)
    def get_enrollment(payer_id: str):
        return service.enrollment_view(payer_id)

    @app.delete("/internal/enrollments/{payer_id}", dependencies=wall)
    def delete_enrollment(payer_id: str):
        service.forget_enrollment(payer_id)
        return {"ok": True}

    @app.api_route("/pay/return", methods=["GET", "POST"])
    def browser_return(op: str | None = None, enr: str | None = None):
        if bool(op) == bool(enr):
            fail("invalid_return", "Supply exactly one operation or enrollment id", 422)
        if op:
            service.refresh_operation(op)
            return RedirectResponse("/admin", status_code=303)
        record = service.refresh_enrollment(enr)
        target = "/admin?card=1" if record["status"] == "ACTIVE" and not record.get("forgotten") else "/admin"
        return RedirectResponse(target, status_code=303)

    @app.post("/pay/callback")
    async def callback(request: Request, background: BackgroundTasks):
        iid = service.receive_callback(await request.body(), request.headers.get("content-type", ""))
        background.add_task(service.process_callback, iid)
        return {"ok": True}

    @app.post("/lab/reset", dependencies=gateway)
    def reset(body: ResetBody):
        service.reset(body.force)
        return {"ok": True}

    @app.post("/lab/faults", dependencies=gateway)
    def faults(body: FaultBody):
        service.store.db.exec("INSERT OR REPLACE INTO settings VALUES ('timeout_next_dispatch',?)",
                              "true" if body.timeout_next_dispatch else "false")
        return {"ok": True}

    return app


app = create_app()
