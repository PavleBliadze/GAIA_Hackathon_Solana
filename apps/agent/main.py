"""Agent service: shopper UI (Georgian voice + text), LLM loop, MCP client, speech."""
from __future__ import annotations

import hmac
import time
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from apps.agent import llm, speech
from apps.agent.tools import SEC, Ctx, ToolError, t_propose_purchase, wall, broker
from packages.security.privacy import project, redact
from packages.contracts.config import env
from packages.contracts.svc import service_guard

app = FastAPI(title="VeriPay agent")
HERE = Path(__file__).parent
_sessions: dict[str, tuple[float, dict]] = {}


def shopper(request: Request) -> dict:
    cookie = request.cookies.get("ojk_shopper")
    if not cookie:
        raise HTTPException(401, detail={"code": "login_required", "message": "shopper login required"})
    hit = _sessions.get(cookie)
    if hit and hit[0] > time.time():
        s = hit[1]
    else:
        r = wall.post("/internal/sessions/introspect", json={"cookie": cookie})
        s = r.json() if r.status_code == 200 else {"active": False}
        if not s.get("active") or s.get("role") != "shopper":
            raise HTTPException(401, detail={"code": "login_required", "message": "shopper login required"})
        _sessions[cookie] = (time.time() + 30, s)
    s = dict(s, cookie=cookie)
    if request.method == "POST":
        tok = request.headers.get("X-CSRF", "")
        if not hmac.compare_digest(tok, s["csrf"]):
            raise HTTPException(403, detail={"code": "csrf", "message": "missing or invalid CSRF token"})
    return s


@app.get("/health")
def health():
    return {"ok": True, "service": "agent", "llm": bool(env("OPENAI_API_KEY")), "model": llm.model_name(), "voice": speech.available()}


@app.get("/app", response_class=HTMLResponse)
def user_app(request: Request):
    if not request.cookies.get("ojk_shopper"):
        return RedirectResponse("/enter/user", status_code=303)
    return HTMLResponse((HERE / "user.html").read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


@app.get("/shop", response_class=HTMLResponse)
def shop_page():
    return RedirectResponse("/app", status_code=303)


def safety_reply(signals: list[str], alerted: bool) -> str:
    """Fixed reply for a flagged chat message. Says the family was told only if the alert was delivered."""
    told = ("ოჯახის წევრს შესაბამისი შეტყობინება გაეგზავნა." if alerted
            else "ოჯახის წევრს შეტყობინება ვერ გაეგზავნა. გთხოვთ, თავად დაურეკოთ.")
    if "policy_override" in signals:
        return "შესყიდვის წესებს და ლიმიტებს ჩატიდან ვერ შევცვლი. მათ მხოლოდ ბარათის მფლობელი ცვლის. ლიმიტზე მეტი შესყიდვა მის დადასტურებას დაელოდება. " + told
    return ("ეს მოთხოვნა საეჭვოა. მითითებული გადახდის მიმღები ვერ გადამოწმდა. თანხა არ გადარიცხულა და " + told[0].lower() + told[1:]
            if alerted else "ეს მოთხოვნა საეჭვოა. მითითებული გადახდის მიმღები ვერ გადამოწმდა. თანხა არ გადარიცხულა. " + told) + \
        " ბარათის ან SMS კოდი არავის უთხრათ."


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=1000)


@app.post("/shop/api/chat")
async def chat(body: ChatIn, s: dict = Depends(shopper)):
    ctx = Ctx(s["cookie"])
    try:
        checked = await broker.arequest("POST", "/internal/input", json={"text": body.text}, headers=ctx.headers())
        if checked.status_code != 200:
            raise ToolError("input_check_unavailable")
        value = checked.json()
        if value["signals"]:
            reply = safety_reply(value["signals"], bool(value.get("alerted")))
            if value["redacted"]:
                reply += " პირადი მონაცემები და კოდები საუბარში არ შეიყვანოთ."
            return {"reply": reply, "events": [], "trace_id": ctx.trace_id}
        if value["redacted"]:
            return {"reply": "პირადი მონაცემები საუბარში არ შეიყვანოთ. აქ დაწერეთ მხოლოდ სასურველი პროდუქტი.", "events": [], "trace_id": ctx.trace_id}
        result = await llm.chat(s["user_id"], ctx, value["text"])
        return {**project(result), "trace_id": ctx.trace_id}
    except ToolError as e:
        return JSONResponse({"reply": "ბოდიში, სისტემა ახლა ვერ პასუხობს. სცადეთ ცოტა ხანში.", "events": [], "error": "security_check_unavailable"})
    except Exception as e:  # noqa: BLE001
        return JSONResponse({"reply": "ბოდიში, რაღაც შეფერხდა. სცადეთ თავიდან.", "events": [], "error": "service_unavailable"})


class ChooseIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sku: str
    quantity: int = Field(default=1, ge=1, le=10)
    alternatives: list[str] = Field(default_factory=list, max_length=2)
    words: str = Field(default="", max_length=500)


@app.post("/shop/api/choose")
async def choose(body: ChooseIn, s: dict = Depends(shopper)):
    """The shopper TAPPED an option card: a clear choice, so propose it directly (no LLM round-trip)."""
    ctx = Ctx(s["cookie"])
    try:
        res = await t_propose_purchase(ctx, body.sku, body.quantity, body.alternatives, body.words, "shopper tapped this option")
    except ToolError as e:
        return JSONResponse({"reply": "ეს ვარიანტი ახლა ხელმისაწვდომი აღარ არის. სცადეთ სხვა.", "events": [], "error": str(e)[:200]})
    hist = llm.HISTORY.setdefault(s["user_id"], [])
    hist.append({"role": "user", "content": f"[ეკრანზე შევეხე და ავირჩიე: {body.sku}]"})
    hist.append({"role": "assistant", "content": f"[propose_purchase → {res['proposal_id']}, status {res['status']}]"})
    if res["status"] == "DENIED":
        reply = "ამ შეკვეთის გაკეთება ვერ ხერხდება: " + "; ".join(res.get("reasons_ka") or [])
    else:
        reply = "შეამოწმეთ ბარათი ეკრანზე. თუ სწორია, დააჭირეთ „დიახ“."
    return {"reply": reply, "events": ctx.events, "proposal": res}


@app.post("/shop/api/stt")
async def stt(request: Request, s: dict = Depends(shopper)):
    data = await request.body()
    if len(data) > 3_000_000:
        raise HTTPException(413, detail={"code": "too_long", "message": "recording too long"})
    import asyncio

    return await asyncio.to_thread(speech.transcribe, data, request.headers.get("content-type", "audio/webm"))


class TtsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=600)


@app.post("/shop/api/tts")
async def tts(body: TtsIn, s: dict = Depends(shopper)):
    import asyncio

    audio = await asyncio.to_thread(speech.synthesize, body.text)
    if not audio:
        return Response(status_code=204)
    return Response(audio, media_type="audio/mpeg")


@app.post("/shop/api/forget")
def forget(s: dict = Depends(shopper)):
    llm.HISTORY.pop(s["user_id"], None)
    llm.SIMPLE_CHOICES.pop(s["cookie"], None)
    return {"ok": True}


@app.get("/shop/api/info")
def info(s: dict = Depends(shopper)):
    return {"llm": bool(env("OPENAI_API_KEY")), "voice": speech.available() and bool(s.get("voice")), "name_ka": s.get("name_ka"),
            "persona": s.get("persona"), "csrf": s["csrf"]}


@app.post("/lab/reset")
def lab_reset(caller: str = Depends(service_guard(SEC, {"gateway"}))):
    llm.HISTORY.clear()
    llm.SIMPLE_CHOICES.clear()
    _sessions.clear()
    return {"ok": True}
