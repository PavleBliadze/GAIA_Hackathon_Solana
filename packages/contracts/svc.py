"""Service-to-service plumbing shared by all apps.

Usage in a service:
    SEC = ServiceSecrets("payments")
    require_wall = service_guard(SEC, {"wall"})
    @app.post("/internal/operations")
    def create(body: ..., caller: str = Depends(require_wall)): ...

    wall = ServiceClient(SEC, "wall")
    r = wall.post("/internal/operations/op_1/claim", json={...})
"""
from __future__ import annotations

import httpx
from fastapi import HTTPException, Request

from packages.contracts.config import ServiceSecrets, service_url
from packages.security import SERVICE_HEADER, TOKEN_HEADER, SecurityError, check_service


def service_guard(sec: ServiceSecrets, allowed_callers: set[str]):
    """FastAPI dependency: authenticates the calling service; returns its name."""

    def dep(request: Request) -> str:
        try:
            return check_service(dict(request.headers), sec.allowed_callers, must_be=allowed_callers)
        except SecurityError as e:
            raise HTTPException(status_code=401, detail=str(e)) from e

    return dep


class ServiceClient:
    """HTTP client that authenticates as `sec.service` when calling `target`."""

    def __init__(self, sec: ServiceSecrets, target: str, timeout: float = 15.0):
        self.sec = sec
        self.target = target
        self.base = service_url(target)
        self.timeout = timeout

    def headers(self, extra: dict | None = None) -> dict:
        h = {SERVICE_HEADER: self.sec.service, TOKEN_HEADER: self.sec.service_token}
        if extra:
            h.update(extra)
        return h

    def request(self, method: str, path: str, *, headers: dict | None = None, **kw) -> httpx.Response:
        with httpx.Client(base_url=self.base, timeout=self.timeout) as c:
            return c.request(method, path, headers=self.headers(headers), **kw)

    def get(self, path: str, **kw) -> httpx.Response:
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw) -> httpx.Response:
        return self.request("POST", path, **kw)

    async def arequest(self, method: str, path: str, *, headers: dict | None = None, **kw) -> httpx.Response:
        async with httpx.AsyncClient(base_url=self.base, timeout=self.timeout) as c:
            return await c.request(method, path, headers=self.headers(headers), **kw)
