"""Direct, sandbox-only rail smoke test; amounts are integer tetri.

Run with no arguments to create both hosted and card verification checkouts.
Other modes: --status ORDER_ID; --recurring RECTOKEN; --reverse ORDER_ID --amount 50.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

# Support both `python scripts/flitt_smoke.py` and `python -m scripts.flitt_smoke`.
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from apps.payments.flitt import FlittClient, FlittError, redacted
from packages.contracts.config import ServiceSecrets, public_base_url


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--status", metavar="ORDER_ID")
    mode.add_argument("--recurring", metavar="RECTOKEN")
    mode.add_argument("--reverse", metavar="ORDER_ID")
    parser.add_argument("--amount", type=int, help="Refund amount in integer tetri (100 = 1 GEL)")
    args = parser.parse_args()
    if args.reverse and (args.amount is None or args.amount <= 0):
        parser.error("--reverse requires --amount with positive integer tetri")
    if args.amount is not None and not args.reverse:
        parser.error("--amount is only used with --reverse")
    evidence = {"at": datetime.now(timezone.utc).isoformat(), "sandbox": True, "attempts": [], "results": []}

    def attempt(action: str, order_id: str, amount: int | None = None):
        evidence["attempts"].append({"action": action, "order_id": order_id, "amount": amount})
        print(f"{action}: order_id={order_id}", flush=True)

    def report(action: str, order_id: str, result: dict):
        item = redacted({"action": action, "order_id": order_id, "result": result})
        # Also scrub echoed token text, including provider diagnostic strings.
        encoded = json.dumps(item, ensure_ascii=False)
        if args.recurring:
            encoded = encoded.replace(args.recurring, args.recurring[:4] + "…")
        item = json.loads(encoded)
        evidence["results"].append(item)
        print(json.dumps(item, ensure_ascii=False, indent=2))

    exit_code = 0
    try:
        rail = FlittClient(ServiceSecrets("payments").json("flitt.json"))
        if args.status:
            attempt("status", args.status)
            report("status", args.status, rail.status(args.status))
        elif args.recurring:
            oid = "smoke_rec_" + uuid4().hex
            attempt("recurring", oid, 50)
            result = rail.recurring(order_id=oid, order_desc="VeriPay sandbox smoke recurring", amount=50,
                                    currency="GEL", rectoken=args.recurring)
            report("recurring", oid, result)
            report("status", oid, rail.status(oid))
        elif args.reverse:
            attempt("reverse", args.reverse, args.amount)
            report("reverse", args.reverse, rail.reverse(args.reverse, args.amount, "VeriPay sandbox smoke refund"))
            report("status", args.reverse, rail.status(args.reverse))
        else:
            for verification in (False, True):
                oid = ("smoke_enr_" if verification else "smoke_pay_") + uuid4().hex
                params = {"order_id": oid, "order_desc": "VeriPay sandbox smoke checkout", "amount": 100,
                          "currency": "GEL", "lifetime": 900,
                          # Smoke orders belong to this script, not the payments service's DB.
                          "response_url": f"{public_base_url()}/payer",
                          "server_callback_url": f"{public_base_url()}/pay/callback"}
                if verification:
                    params.update(verification="Y", required_rectoken="Y")
                attempt("verification_checkout" if verification else "hosted_checkout", oid, 100)
                report("verification_checkout" if verification else "hosted_checkout", oid, rail.checkout(**params))
    except (FlittError, RuntimeError):
        evidence["error"] = "Sandbox credentials refused, missing configuration, or provider outcome unknown; do not retry a charge/refund blindly."
        print(evidence["error"], file=sys.stderr)
        exit_code = 1
    finally:
        directory = ROOT / "docs" / "evidence"
        directory.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")
        path = directory / f"flitt_smoke_{timestamp}.json"
        path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Evidence: {path}")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
