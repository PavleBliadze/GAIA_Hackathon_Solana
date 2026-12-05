"""Live conversational search checks; no purchase is confirmed. --direct checks local agent edits before restarting."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from smoke_flow import csrf, login


def main():
    client = login("nino")
    headers = {"X-CSRF": csrf(client, "shopper")}
    direct = "--direct" in sys.argv
    if direct:
        from apps.agent import llm
        from apps.agent.tools import Ctx
    cases = [
        ("გამარჯობა, მინდა შაომის ელექტრო ჩაიდნის ყიდვა", "exact"),
        ("მინდა Philips-ის ელექტრო ჩაიდანი", "related"),
        ("ველოსიპედის ყიდვა მინდა", "unavailable"),
    ]
    try:
        for message, kind in cases:
            client.post("/shop/api/forget", json={}, headers=headers).raise_for_status()
            if direct:
                llm.HISTORY.clear()
                result = asyncio.run(llm.chat("nino", Ctx(client.cookies.get("ojk_shopper")), message))
            else:
                r = client.post("/shop/api/chat", json={"text": message}, headers=headers)
                r.raise_for_status()
                result = r.json()
            assert not result.get("error"), result
            events = result.get("events", [])
            options = [e for e in events if e["type"] == "options"]
            print(kind, "mode:", result.get("mode"), "reply:", result["reply"], flush=True)
            if kind == "exact":
                assert options and options[-1]["items"], result
                assert all("xiaomi" in i["title_ka"].lower() for i in options[-1]["items"]), result
            elif kind == "related":
                assert options and options[-1]["items"], result
                assert all(not e["submit_request"] for e in options), result
                assert not any(e["type"] == "proposal" for e in events), result
            else:
                assert result["reply"] and len(result["reply"]) > 80, result
                assert any(term in result["reply"] for term in ("ჩაიდან", "ნათურ", "თერმომეტრ", "მედიკამენტ", "სურსათ", "პარაცეტამოლ")), result
                assert not any(e.get("submit_request") or e["type"] == "proposal" for e in events), result
            print("PASS", kind, flush=True)
    finally:
        client.post("/shop/api/forget", json={}, headers=headers)
        client.close()


if __name__ == "__main__":
    main()
