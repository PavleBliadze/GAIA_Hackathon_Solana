"""Live refinement smoke test. Preserves existing data; cancels only its own test request."""
from __future__ import annotations

from smoke_flow import BASE, csrf, login


def main():
    shopper, payer = login("nino"), login("giorgi")
    sh, ph = {"X-CSRF": csrf(shopper, "shopper")}, {"X-CSRF": csrf(payer, "payer")}
    pid = None
    try:
        r = shopper.post("/shop/api/chat", json={"text": "გამარჯობა მედიკამენტების ყიდვა მინდა"}, headers=sh)
        r.raise_for_status()
        d = r.json()
        assert not d.get("events") and "რომელი" in d["reply"], d
        print("PASS broad medicine request asks for a name")

        d = shopper.post("/shop/api/chat", json={"text": "ჩაიდანი მინდა"}, headers=sh).json()
        options = next(e for e in d["events"] if e["type"] == "options")
        items = options["items"]
        assert options["submit_request"] and len(items) > 1
        assert items[0]["total_gel"] == min(i["total_gel"] for i in items)
        print("PASS cheapest matching offer selected for automatic request submission")

        d = shopper.post("/shop/api/choose", headers=sh, json={"sku": items[0]["sku"],
            "quantity": 1, "alternatives": [i["sku"] for i in items[1:]], "words": "refinement smoke: kettle"}).json()
        pid = d["proposal"]["proposal_id"]
        v = next(p for p in shopper.get("/w/shopper/state").json()["proposals"] if p["proposal_id"] == pid)
        old_hash = v["authority_hash"]
        r = shopper.post(f"/w/shopper/p/{pid}/confirm", headers=sh, json={"authority_hash": old_hash})
        assert r.status_code == 200 and r.json()["status"] == "AWAITING_PAYER_APPROVAL", r.text
        v = r.json()
        alt = next(a for a in v["alternatives"] if a["eligible"])
        r = shopper.post(f"/w/shopper/p/{pid}/option", headers=sh, json={
            "alt_index": alt["index"], "authority_hash": alt["authority_hash"], "current_hash": old_hash})
        assert r.status_code == 200, r.text
        v = r.json()
        assert v["proposal_id"] == pid and v["quote"]["checkout_id"] == alt["quote"]["checkout_id"]
        assert v["status"] == "AWAITING_PAYER_APPROVAL" and v["authority_hash"] != old_hash
        print("PASS alternative updates the same pending request")
        r = payer.post(f"/admin/api/p/{pid}/approve", headers=ph, json={"authority_hash": old_hash})
        assert r.status_code == 409, r.text
        print("PASS stale payer approval refused")
        state = payer.get("/admin/api/state").json()
        assert "auto_daily" in state["limits"] and "category_limits" in state
        assert all(c["description"] for c in state["categories"])
        # Registration may still be pending. Do not complete it or change the user's settings.
        req = payer.get(f"/console/api/proposal/{pid}").json()
        assert req["quote"]["lines"][0]["sku"] == alt["quote"]["lines"][0]["sku"]
        print("PASS admin sees updated choice and refined settings")
    finally:
        if pid:
            shopper.post(f"/w/shopper/p/{pid}/cancel", headers=sh, json={}).raise_for_status()
            print("Cleaned up the smoke-test request (canceled)")
        shopper.close()
        payer.close()


if __name__ == "__main__":
    main()
