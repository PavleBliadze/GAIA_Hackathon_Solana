"""Print the generated test accounts (passwords live only in git-ignored secrets/accounts.json)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.stdout.reconfigure(encoding="utf-8")
acc = json.loads((ROOT / "secrets" / "accounts.json").read_text(encoding="utf-8"))
ROLES = {"nino": "shopper  /shop    elderly parent (voice)", "giorgi": "payer    /payer   Nino's son (card owner)",
         "luka": "shopper  /shop    child 8 (template)", "tamar": "payer    /payer   Luka's mother",
         "levan": "shopper  /shop    employee (template)", "ana": "payer    /payer   Levan's manager",
         "lab": "operator /console Wall console, all families", "security": "observer /security read-only evidence"}
print("VeriPay SANDBOX test accounts (synthetic people) — login at http://localhost:8000/login")
for u, pw in acc.items():
    print(f"  {u:<7} {pw:<14} {ROLES.get(u, '')}")
print("Tip: http://localhost:8000/lab gives one-click login links.")
