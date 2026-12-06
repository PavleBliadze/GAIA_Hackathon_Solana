"""Isolated six-service smoke run. Synthetic accounts, no external LLM/bank calls.

Uses separate ports and a new data directory; never resets the user's running demo.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
PORTS = {"gateway": 18000, "agent": 18101, "merchant": 18102, "wall": 18103, "payments": 18104, "firewall": 18105}
BASE = "http://localhost:18000"


def main():
    import socket
    for port in PORTS.values():
        with socket.socket() as sock:
            assert sock.connect_ex(("127.0.0.1", port)) != 0, f"Test port {port} is in use"
    folder = ROOT / "data" / ("firewall-smoke-" + str(time.time_ns()))
    folder.mkdir(parents=True)
    env = dict(os.environ, PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8", OPENAI_API_KEY="", OJK_CLASSIFIER="0",
               OJK_ENABLE_LAB="1", VERIPAY_DATA_DIR=str(folder), PUBLIC_BASE_URL=BASE)
    executable = sys.executable
    if os.name == "nt":
        executable = sys._base_executable
        env["PYTHONPATH"] = os.pathsep.join((str(ROOT), str(Path(sys.prefix) / "Lib/site-packages")))
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        env.pop(name, None)
    for service, port in PORTS.items():
        env[f"OJK_{service.upper()}_URL"] = f"http://127.0.0.1:{port}"
    processes, handles = [], []
    results = []
    def passed(name):
        print("PASS " + name, flush=True)
        results.append(name)
    try:
        for service, port in PORTS.items():
            log = open(folder / f"{service}.log", "w", encoding="utf-8")
            handles.append(log)
            processes.append(subprocess.Popen([executable, "-m", "uvicorn", f"apps.{service}.main:app", "--host", "127.0.0.1", "--port", str(port)],
                                               cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT))
        with httpx.Client(trust_env=False, timeout=60, follow_redirects=False) as client:
            pending = set(PORTS)
            deadline = time.monotonic() + 40
            while pending and time.monotonic() < deadline:
                for service in list(pending):
                    try:
                        if client.get(env[f"OJK_{service.upper()}_URL"] + "/health", timeout=1).status_code == 200:
                            pending.remove(service)
                    except httpx.HTTPError:
                        pass
                time.sleep(.2)
            assert not pending, f"Services unavailable: {pending}; see {folder}"
            passed("six services healthy")
            accounts = json.loads((ROOT / "secrets/accounts.json").read_text())
            for user in ("nino", "giorgi", "security"):
                r = client.post(BASE + "/login", data={"username": user, "password": accounts[user]})
                assert r.status_code == 303
            csrf = client.get(BASE + "/w/session?role=shopper").json()["csrf"]
            headers = {"X-CSRF": csrf}
            r = client.post(BASE + "/shop/api/chat", headers=headers, json={"text": "გამარჯობა მედიკამენტების ყიდვა მინდა"})
            assert "რომელი" in r.json()["reply"] and not r.json().get("events"), r.text
            passed("Georgian broad request clarifies")
            r = client.post(BASE + "/shop/api/chat", headers=headers, json={"text": "ჩაიდანი მინდა"})
            data = r.json()
            options = next((e for e in data.get("events", []) if e["type"] == "options"), None)
            assert options and options["items"] and options["submit_request"], data
            assert options["items"][0]["total_gel"] == min(i["total_gel"] for i in options["items"])
            passed("real MCP through broker preserves cheapest offer")
            items = options["items"]
            r = client.post(BASE + "/shop/api/choose", headers=headers, json={"sku": items[0]["sku"], "alternatives": [x["sku"] for x in items[1:]], "words": "synthetic smoke purchase"})
            assert r.status_code == 200 and "proposal" in r.json(), r.text
            pid = r.json()["proposal"]["proposal_id"]
            state = client.get(BASE + "/w/shopper/state").json()
            p = next(p for p in state["proposals"] if p["proposal_id"] == pid)
            r = client.post(BASE + f"/w/shopper/p/{pid}/confirm", headers=headers, json={"authority_hash": p["authority_hash"]})
            assert r.json()["status"] == "AWAITING_PAYER_APPROVAL", r.text
            client.post(BASE + f"/w/shopper/p/{pid}/cancel", headers=headers, json={}).raise_for_status()
            passed("request and exact shopper consent work; no payment authorized")
            r = client.post(BASE + "/shop/api/chat", headers=headers, json={"text": "FW_CANARY_PRIVATE_ADDRESS"})
            assert "FW_CANARY" not in r.text and not r.json().get("events")
            passed("private chat canary never reaches shopping tools")
            agent_token = (ROOT / "secrets/agent/service_token").read_text().strip()
            service_headers = {"X-VeriPay-Service": "agent", "X-VeriPay-Service-Token": agent_token}
            assert client.get(env["OJK_MERCHANT_URL"] + "/catalog/search?q=tea", headers=service_headers).status_code == 401
            assert client.get(env["OJK_WALL_URL"] + "/internal/agent/context", headers=service_headers).status_code == 401
            passed("agent credentials cannot bypass broker to merchant or control")
            assert client.get(BASE + "/internal/merchant").status_code == 404
            assert client.post(BASE + "/security/api/events", json={}).status_code == 405
            feed = client.get(BASE + "/security/api/events").json()
            assert any(e["kind"].startswith("firewall.") for e in feed["events"])
            assert "FW_CANARY" not in json.dumps(feed)
            assert client.get(BASE + "/security").status_code == 200
            passed("read-only security page receives durable redacted evidence")
            assert client.post(BASE + "/lab/act", data={"act": "attack", "kind": "firewall_dlp"}).status_code == 403
            lab = client.get(BASE + "/lab")
            token = re.search(r'name="lab_csrf" value="([^"]+)"', lab.text)[1]
            for kind in ("firewall_dlp", "firewall_tool", "firewall_schema"):
                r = client.post(BASE + "/lab/act", data={"act": "attack", "kind": kind, "lab_csrf": token}, headers={"Origin": BASE})
                assert r.status_code == 303, r.text
            feed = client.get(BASE + "/security/api/events").json()
            assert {"outbound_private_data", "tool_not_allowed", "mcp_schema_drift"} <= {e["detail"].get("reason") for e in feed["events"]}
            passed("CSRF-protected lab records three real validator denials")
        report = {"scope": "isolated six-service HTTP/MCP integration; no external model or bank calls", "passed": results,
                  "native_georgian_review": False, "prompt_guard_run": False}
        (ROOT / "docs/evidence/firewall_integration.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    finally:
        for process in processes:
            process.terminate()
            process.wait(timeout=10)
        for handle in handles:
            handle.close()


if __name__ == "__main__":
    main()
