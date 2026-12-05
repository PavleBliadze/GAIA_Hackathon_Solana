"""End-to-end smoke over the gateway (services must be running: python scripts/run_all.py).
Drives the same HTTP routes the browser uses. Run: python tests/e2e/smoke_flow.py"""
from __future__ import annotations

import re
import sys

import httpx

BASE = "http://127.0.0.1:8000"
sys.stdout.reconfigure(encoding="utf-8")


def lab_post(client: httpx.Client, body: dict):
    page = client.get("/lab")
    token = re.search(r'name="lab_csrf" value="([^"]+)"', page.text)[1]
    return client.post("/lab/act", data={**body, "lab_csrf": token})


def login(user: str) -> httpx.Client:
    c = httpx.Client(base_url=BASE, timeout=90, follow_redirects=False)
    r = lab_post(c, {"act": "invite", "user": user})
    assert r.status_code == 303 and "/invite/" in r.headers["location"], r.text[:200]
    r = c.get(r.headers["location"])
    assert r.status_code == 303, r.text[:200]
    return c


def csrf(c: httpx.Client, role: str) -> str:
    return c.get(f"/w/session?role={role}").json()["csrf"]


def ok(label: str, cond: bool, extra=""):
    print(("PASS " if cond else "FAIL ") + label, extra)
    if not cond:
        global FAILED
        FAILED = True


FAILED = False


def main():
    lab_client = httpx.Client(base_url=BASE, timeout=90)
    lab_post(lab_client, {"act": "reset"})
    nino = login("nino")
    tok = csrf(nino, "shopper")
    h = {"X-CSRF": tok}
    info = nino.get("/shop/api/info").json()
    ok("shopper session", info.get("name_ka") == "ნინო", info)

    r = nino.post("/shop/api/chat", json={"text": "ჩაიდანი მჭირდება"}, headers=h).json()
    opts = [e for e in r.get("events", []) if e["type"] == "options"]
    ok("search shows up to 3 options", bool(opts) and 1 <= len(opts[0]["items"]) <= 3, r.get("reply"))
    skus = [i["sku"] for i in opts[0]["items"]] if opts else []
    print("   options:", [(i["sku"], i["total_gel"]) for i in opts[0]["items"]] if opts else None)

    target = "EE-21473" if "EE-21473" in skus else skus[-1]
    alts = [s for s in skus if s != target][:2]
    r = nino.post("/shop/api/choose", json={"sku": target, "alternatives": alts, "words": "ჩაიდანი მჭირდება"}, headers=h).json()
    pid = r["proposal"]["proposal_id"]
    ok("proposal created, awaiting shopper confirmation", r["proposal"]["status"] == "AWAITING_SHOPPER_CONFIRMATION", r["proposal"])

    st = nino.get("/w/shopper/state").json()
    v = next(p for p in st["proposals"] if p["proposal_id"] == pid)
    bad = nino.post(f"/w/shopper/p/{pid}/confirm", json={"authority_hash": v["authority_hash"]})
    ok("confirm without CSRF refused", bad.status_code == 403, bad.status_code)
    r = nino.post(f"/w/shopper/p/{pid}/confirm", json={"authority_hash": v["authority_hash"]}, headers=h).json()
    ok("kettle → ASK (waiting for payer)", r["status"] == "AWAITING_PAYER_APPROVAL" and r["decision"] == "ASK", (r["status"], r.get("reasons_en")))

    giorgi = login("giorgi")
    page = giorgi.get(f"/payer/p/{pid}").text
    ok("payer sees approval slip", "დადასტურება" in page and "შევთავაზო" in page)
    ptok = csrf(giorgi, "payer")
    # approve & suggest the cheapest alternative
    pv = giorgi.get(f"/console/api/proposal/{pid}").json()
    elig = [a for a in pv["alternatives"] if a["eligible"]]
    ok("alternatives eligible", len(elig) >= 1, [(a["quote"]["lines"][0]["sku"], a["quote"]["total"]) for a in pv["alternatives"]])
    cheapest = min(elig, key=lambda a: a["quote"]["total"])
    r = giorgi.post(f"/payer/p/{pid}/suggest", data={"csrf": ptok, "alt_index": cheapest["index"], "authority_hash": cheapest["authority_hash"]})
    ok("approve & suggest", r.status_code == 303 and "error" not in r.headers["location"], r.headers.get("location"))
    st = nino.get("/w/shopper/state").json()
    v = next(p for p in st["proposals"] if p["proposal_id"] == pid)
    ok("shopper sees suggestion", v["status"] == "AWAITING_SHOPPER_ACCEPTANCE", v["status"])
    r = nino.post(f"/w/shopper/p/{pid}/suggestion", json={"action": "accept", "authority_hash": v["authority_hash"]}, headers=h).json()
    ok("accept → payment authorized", r["status"] in ("PAYMENT_PENDING", "BANK_AUTH"), r["status"])
    import time
    for _ in range(30):
        v = giorgi.get(f"/console/api/proposal/{pid}").json()
        if v["status"] == "BANK_AUTH" and v["operation"] and v["operation"]["checkout_url"]:
            break
        time.sleep(1)
    ok("hosted Flitt sandbox checkout created", v["status"] == "BANK_AUTH" and "pay.flitt.com" in (v["operation"] or {}).get("checkout_url", ""),
       (v["status"], (v["operation"] or {}).get("checkout_url", "")[:80]))

    # medicine without saved card -> ASK; over limit -> DENY
    r = nino.post("/shop/api/chat", json={"text": "პარაცეტამოლი"}, headers=h).json()
    o = [e for e in r["events"] if e["type"] == "options"]
    if o:
        r = nino.post("/shop/api/choose", json={"sku": "GPC-286", "alternatives": []}, headers=h).json()
        p2 = r["proposal"]["proposal_id"]
        st = nino.get("/w/shopper/state").json()
        v = next(p for p in st["proposals"] if p["proposal_id"] == p2)
        r = nino.post(f"/w/shopper/p/{p2}/confirm", json={"authority_hash": v["authority_hash"]}, headers=h).json()
        ok("standing medicine without saved card → ASK with reason", r["decision"] == "ASK", r.get("reasons_en"))
    r = nino.post("/shop/api/chat", json={"text": "მიკროტალღური"}, headers=h).json()
    if [e for e in r["events"] if e["type"] == "options"]:
        r = nino.post("/shop/api/choose", json={"sku": "EE-3336"}, headers=h).json()
        ok("microwave 185 ₾ → DENIED", r["proposal"]["status"] == "DENIED", r["proposal"].get("reasons_ka"))

    for kind in ("recipient_swap", "address_swap", "over_limit_direct", "prescription", "fake_approval", "cross_tenant", "double_execution"):
        res = lab_post(lab_client, {"act": "attack", "kind": kind})
    lab = httpx.get(BASE + "/lab").text
    blocked = lab.count("tag pass\">blocked")
    notblocked = lab.count("NOT BLOCKED")
    ok("lab attacks blocked", notblocked == 0 and blocked >= 5, f"blocked={blocked} not_blocked={notblocked}")
    feed = login("lab").get("/console/api/feed").json()["events"]
    ok("console audit feed", len(feed) > 10, len(feed))
    print("\nRESULT:", "FAILED" if FAILED else "ALL PASSED")


if __name__ == "__main__":
    main()
