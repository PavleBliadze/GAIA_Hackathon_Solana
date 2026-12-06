"""Solana DEVNET rail: settle an approved order in "VeriPay Test GEL" (SPL token, 6 decimals, 1 token = 1 GEL).

Test funds only. The RPC's genesis hash is checked: anything other than devnet is refused before signing.

How it fits the existing flow (nothing upstream changes):
  control approves + signs the payment mandate -> merchant consumes it -> payments.create() -> this rail.
  hold()   one transaction: SPL TransferChecked (sponsor token account -> merchant token account), signed by the
           payments DELEGATE key, plus a Memo binding order id, payment id, shop and amount.
           The delegate can move at most the allowance the sponsor approved on-chain (ApproveChecked, see
           scripts/solana_setup.py). Above it the Token Program itself rejects the transfer -> RailDeclined.
  status() reads the transaction back from devnet (getTransaction, jsonParsed) and marks it PAID only if
           it succeeded AND source, destination, mint, authority, exact amount and memo all match. A mismatch is
           FAILED "receipt_mismatch". Not found yet -> PROCESSING (never resent: the signature is the reference).
  capture  no-op (settlement is immediate). void is refused (money already moved; use a refund).
  refund   merchant-signed reverse TransferChecked to the original sponsor account, memo references the payment.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import httpx
from solders.hash import Hash
from solders.keypair import Keypair
from solders.message import Message
from solders.pubkey import Pubkey
from solders.transaction import Transaction
from spl.memo.constants import MEMO_PROGRAM_ID
from spl.memo.instructions import create_memo
from spl.memo.models import MemoParams
from spl.token.constants import TOKEN_PROGRAM_ID
from spl.token.instructions import transfer_checked
from spl.token.models import TransferCheckedParams

from .base import RailDeclined, RailRejected, RailUnknown

ROOT = Path(__file__).resolve().parents[2]
KEYS = ROOT / ".keys" / "solana"
DEVNET_GENESIS = "EtWTRABZaYq6iMfeYKouRu166VU2xqa1wcaWoxPkrZBG"
DECIMALS = 6
UNITS_PER_TETRI = 10 ** DECIMALS // 100  # 10,000


def explorer_tx(sig: str) -> str:
    return f"https://explorer.solana.com/tx/{sig}?cluster=devnet"


def load_keypair(name: str) -> Keypair:
    return Keypair.from_bytes(bytes(json.loads((KEYS / f"{name}.json").read_text())))


def load_config() -> dict[str, Any] | None:
    p = KEYS / "config.json"
    return json.loads(p.read_text()) if p.exists() else None


class Rpc:
    """Minimal async JSON-RPC client (devnet only)."""

    def __init__(self, url: str, http: httpx.AsyncClient | None = None):
        self.url = url
        self.http = http or httpx.AsyncClient(timeout=20)
        self._devnet_checked = False

    async def call(self, method: str, *params: Any) -> Any:
        r = await self.http.post(self.url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)})
        r.raise_for_status()
        body = r.json()
        if "error" in body:
            raise RpcError(body["error"])
        return body["result"]

    async def ensure_devnet(self) -> None:
        if not self._devnet_checked:
            if await self.call("getGenesisHash") != DEVNET_GENESIS:
                raise RailRejected("refused: RPC is not Solana devnet")
            self._devnet_checked = True

    async def send(self, payer: Keypair, signers: list[Keypair], ixs: list) -> tuple[str, bytes]:
        """Sign and build. Returns (signature, raw tx) WITHOUT sending, so the caller can persist the signature first."""
        await self.ensure_devnet()
        bh = (await self.call("getLatestBlockhash", {"commitment": "confirmed"}))["value"]["blockhash"]
        msg = Message.new_with_blockhash(ixs, payer.pubkey(), Hash.from_string(bh))
        tx = Transaction(signers, msg, Hash.from_string(bh))
        return str(tx.signatures[0]), bytes(tx)

    async def broadcast(self, raw: bytes) -> str:
        return await self.call("sendTransaction", base64.b64encode(raw).decode(),
                               {"encoding": "base64", "preflightCommitment": "confirmed"})

    async def token_account(self, address: str) -> dict[str, Any]:
        res = await self.call("getAccountInfo", address, {"encoding": "jsonParsed", "commitment": "confirmed"})
        return res["value"]["data"]["parsed"]["info"]


class RpcError(Exception):
    def __init__(self, err: dict[str, Any]):
        super().__init__(json.dumps(err)[:300])
        self.err = err


class SolanaDevnetRail:
    name = "solana_devnet"
    hold_resend_safe = False  # a fresh blockhash means a new signature: never resend, reconcile by signature

    def __init__(self, config: dict[str, Any], http: httpx.AsyncClient | None = None):
        self.cfg = config
        self.rpc = Rpc(config.get("rpc", "https://api.devnet.solana.com"), http)
        self.delegate = load_keypair("payments")
        self.mint = Pubkey.from_string(config["mint"])
        self.source = Pubkey.from_string(config["sponsor_ata"])
        self.dest = Pubkey.from_string(config["merchant_ata"])

    @staticmethod
    def units(rec: dict[str, Any]) -> int:
        return (int(rec["amount_tetri"]) + int(rec.get("shipping_tetri") or 0)) * UNITS_PER_TETRI

    @staticmethod
    def memo(rec: dict[str, Any]) -> str:
        return (f"VeriPay order={rec['order_id']} pay={rec['payment_id']} shop={rec['shop']} "
                f"amount_tetri={int(rec['amount_tetri']) + int(rec.get('shipping_tetri') or 0)}")

    async def allowance(self) -> dict[str, int]:
        info = await self.rpc.token_account(str(self.source))
        delegated = info.get("delegatedAmount", {}).get("amount", "0") if info.get("delegate") == str(self.delegate.pubkey()) else "0"
        return {"balance": int(info["tokenAmount"]["amount"]), "allowance": int(delegated)}

    async def hold(self, rec: dict[str, Any], card: dict[str, Any] | None, scenario: str | None = None) -> dict[str, Any]:
        amount = self.units(rec)
        ixs = [
            transfer_checked(TransferCheckedParams(program_id=TOKEN_PROGRAM_ID, source=self.source, mint=self.mint,
                                                   dest=self.dest, owner=self.delegate.pubkey(), amount=amount,
                                                   decimals=DECIMALS)),
            create_memo(MemoParams(program_id=MEMO_PROGRAM_ID, signer=self.delegate.pubkey(), message=self.memo(rec).encode())),
        ]
        try:
            sig, raw = await self.rpc.send(self.delegate, [self.delegate], ixs)
        except httpx.HTTPError as e:
            raise RailDeclined("rpc_unavailable", f"devnet unreachable before signing: {e}") from e
        try:
            await self.rpc.broadcast(raw)
        except RpcError as e:  # preflight simulation rejected it: nothing landed on-chain
            code = "chain_rejected"
            try:
                a = await self.allowance()
                if amount > a["allowance"]:
                    code = "onchain_spending_cap_exceeded"
                elif amount > a["balance"]:
                    code = "insufficient_test_tokens"
            except Exception:
                pass
            raise RailDeclined(code, str(e)) from e
        except httpx.HTTPError as e:
            raise RailUnknown(f"sendTransaction timed out; reconcile by signature {sig}") from e
        return {"provider_ref": sig, "approval_url": explorer_tx(sig)}

    async def status(self, rec: dict[str, Any]) -> dict[str, Any]:
        sig = rec["provider_ref"]
        try:
            tx = await self.rpc.call("getTransaction", sig, {"encoding": "jsonParsed", "commitment": "confirmed",
                                                             "maxSupportedTransactionVersion": 0})
        except (httpx.HTTPError, RpcError) as e:
            raise RailUnknown(f"devnet status unavailable: {e}") from e
        returned = sum(int(f["amount"]) for f in rec.get("refunds", []) if f.get("solana_ok"))
        if tx is None:
            return {"status": "PROCESSING", "confirmed_tetri": 0, "returned_tetri": 0, "result_code": None}
        if tx["meta"]["err"] is not None:
            return {"status": "FAILED", "confirmed_tetri": 0, "returned_tetri": 0, "result_code": "chain_error"}
        ok = self.verify(tx, rec)
        if not ok:
            return {"status": "FAILED", "confirmed_tetri": 0, "returned_tetri": 0, "result_code": "receipt_mismatch"}
        total = self.units(rec) // UNITS_PER_TETRI
        status = "PAID" if returned == 0 else ("REFUNDED" if returned >= total else "PARTIALLY_REFUNDED")
        return {"status": status, "confirmed_tetri": total, "returned_tetri": returned, "result_code": "approved",
                "card_mask": "Solana devnet"}

    def verify(self, tx: dict[str, Any], rec: dict[str, Any]) -> bool:
        """Independent check of what actually happened on-chain against what was authorised."""
        transfer_ok = memo_ok = False
        for ix in tx["transaction"]["message"]["instructions"]:
            parsed = ix.get("parsed")
            if ix.get("program") == "spl-token" and isinstance(parsed, dict) and parsed.get("type") == "transferChecked":
                i = parsed["info"]
                transfer_ok = (i["source"] == str(self.source) and i["destination"] == str(self.dest)
                               and i["mint"] == str(self.mint) and i.get("authority") == str(self.delegate.pubkey())
                               and int(i["tokenAmount"]["amount"]) == self.units(rec))
            elif ix.get("program") == "spl-memo":
                memo_ok = parsed == self.memo(rec)
        return transfer_ok and memo_ok

    async def capture(self, rec: dict[str, Any]) -> None:
        return None  # settled immediately on-chain

    async def void(self, rec: dict[str, Any]) -> None:
        raise RailRejected("solana_devnet settles immediately; use a refund")

    async def refund(self, rec: dict[str, Any], amount_tetri: int) -> None:
        merchant = load_keypair("merchant")
        ixs = [
            transfer_checked(TransferCheckedParams(program_id=TOKEN_PROGRAM_ID, source=self.dest, mint=self.mint,
                                                   dest=self.source, owner=merchant.pubkey(),
                                                   amount=int(amount_tetri) * UNITS_PER_TETRI, decimals=DECIMALS)),
            create_memo(MemoParams(program_id=MEMO_PROGRAM_ID, signer=self.delegate.pubkey(),
                                   message=f"VeriPay refund pay={rec['payment_id']} of={rec['provider_ref']}".encode())),
        ]
        sig, raw = await self.rpc.send(self.delegate, [self.delegate, merchant], ixs)
        try:
            await self.rpc.broadcast(raw)
        except RpcError as e:
            raise RailRejected(f"refund rejected on-chain: {e}") from e
        except httpx.HTTPError as e:
            raise RailUnknown(f"refund send timed out; signature {sig}") from e
        for f in reversed(rec.get("refunds", [])):
            if f.get("status") == "PENDING" and not f.get("solana_ok"):
                f["solana_ok"], f["signature"] = True, sig
                break
