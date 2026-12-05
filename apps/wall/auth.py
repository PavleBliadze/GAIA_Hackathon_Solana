"""Browser sessions issued by the Wall (the identity authority).

Role-scoped HttpOnly cookies (ojk_shopper / ojk_payer / ojk_operator) so one browser can hold a shopper,
a payer and an operator session side by side for testing. Cookie = b64(json) + "." + HMAC.
CSRF token = HMAC(secret, "csrf:" + cookie) — must accompany every state-changing request
(form field `csrf` or header `X-CSRF`).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time

from fastapi import HTTPException, Request

from packages.contracts.config import ServiceSecrets
from packages.security import b64u, b64u_decode

SEC = ServiceSecrets("wall")
COOKIE = {"shopper": "ojk_shopper", "payer": "ojk_payer", "operator": "ojk_operator", "observer": "ojk_observer"}
TTL = 12 * 3600


def _secret() -> bytes:
    return SEC.text("session_secret").encode()


def _mac(data: str) -> str:
    return b64u(hmac.new(_secret(), data.encode(), hashlib.sha256).digest())


def issue(user: dict) -> tuple[str, str]:
    body = b64u(json.dumps({"u": user["user_id"], "r": user["role"], "t": user["tenant_id"],
                            "exp": int(time.time()) + TTL, "n": secrets.token_hex(4)}).encode())
    return COOKIE[user["role"]], body + "." + _mac(body)


def parse(cookie: str | None) -> dict | None:
    if not cookie or "." not in cookie:
        return None
    body, mac = cookie.rsplit(".", 1)
    if not hmac.compare_digest(mac, _mac(body)):
        return None
    try:
        d = json.loads(b64u_decode(body))
    except Exception:  # noqa: BLE001
        return None
    if d.get("exp", 0) < time.time():
        return None
    return {"user_id": d["u"], "role": d["r"], "tenant_id": d["t"], "cookie": cookie}


def csrf_for(cookie: str) -> str:
    return _mac("csrf:" + cookie)[:32]


def session(request: Request, role: str) -> dict | None:
    s = parse(request.cookies.get(COOKIE[role]))
    if s and s["role"] == role:
        s["csrf"] = csrf_for(s["cookie"])
        return s
    return None


def require(request: Request, role: str) -> dict:
    s = session(request, role)
    if not s:
        raise HTTPException(status_code=401, detail={"code": "login_required", "message": f"{role} login required"})
    return s


async def check_csrf(request: Request, s: dict) -> None:
    tok = request.headers.get("X-CSRF")
    if not tok:
        ctype = request.headers.get("content-type", "")
        if "form" in ctype:
            form = await request.form()
            tok = form.get("csrf")
        elif "json" in ctype:
            try:
                tok = (await request.json()).get("csrf")
            except Exception:  # noqa: BLE001
                tok = None
    if not tok or not hmac.compare_digest(str(tok), s["csrf"]):
        raise HTTPException(status_code=403, detail={"code": "csrf", "message": "missing or invalid CSRF token"})
