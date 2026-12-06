"""Gateway: the single browser origin. Exposes ONLY browser routes and the Flitt callback.
Internal APIs (/internal, /acp, /catalog, /mcp, service /lab hooks) are never proxied."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from apps.gateway import lab
from packages.contracts.config import ROOT, service_url

app = FastAPI(title="VeriPay gateway")
HERE = Path(__file__).parent
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
app.include_router(lab.router)

# (prefix, target service, allowed methods)
ROUTES = [
    ("/security", "wall", {"GET"}),
    ("/app", "agent", {"GET"}),
    ("/shop", "agent", {"GET", "POST"}),
    ("/admin", "wall", {"GET", "POST"}),
    ("/w/", "wall", {"GET", "POST"}),
    ("/payer", "wall", {"GET", "POST"}),
    ("/console", "wall", {"GET"}),
    ("/login", "wall", {"GET", "POST"}),
    ("/logout", "wall", {"POST"}),
    ("/invite/", "wall", {"GET"}),
    ("/pay/return", "payments", {"GET", "POST"}),
    ("/pay/callback", "payments", {"POST"}),
    ("/media/", "merchant", {"GET"}),
]
HOP = {"connection", "keep-alive", "transfer-encoding", "te", "upgrade", "proxy-authorization", "proxy-authenticate", "trailer", "host", "content-length"}
_client = httpx.AsyncClient(timeout=90)


@app.get("/health")
def health():
    return {"ok": True, "service": "gateway"}


@app.get("/", response_class=HTMLResponse)
def home():
    return HTMLResponse((HERE / "home.html").read_text(encoding="utf-8"))


@app.api_route("/{path:path}", methods=["GET", "POST"])
async def proxy(path: str, request: Request):
    full = "/" + path
    for prefix, svc, methods in ROUTES:
        if full == prefix.rstrip("/") or full.startswith(prefix):
            if request.method not in methods:
                return JSONResponse({"detail": {"code": "method_not_allowed"}}, status_code=405)
            # never let a browser smuggle service-auth headers through
            headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP and not k.lower().startswith(("x-veripay-", "x-ojakhi-"))}
            url = service_url(svc) + full + (("?" + request.url.query) if request.url.query else "")
            try:
                r = await _client.request(request.method, url, headers=headers, content=await request.body(), follow_redirects=False)
            except httpx.HTTPError:
                return HTMLResponse(f"<p>The {svc} service is not running. Start it with <code>python scripts/run_all.py</code>.</p>", status_code=502)
            out = Response(r.content, status_code=r.status_code)
            for k, v in r.headers.multi_items():
                if k.lower() not in HOP and k.lower() != "content-encoding":
                    out.headers.append(k, v)
            return out
    return JSONResponse({"detail": {"code": "not_found", "message": "not exposed by the gateway"}}, status_code=404)
