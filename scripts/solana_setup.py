"""One-time Solana DEVNET setup for the solana_devnet payment rail. Test funds only, never mainnet.

    python -m scripts.solana_setup            # keys, airdrop, test token, accounts, on-chain spending cap
    python -m scripts.solana_setup --cap 150  # re-set the sponsor-approved cap (test GEL)

Creates in .keys/solana/ (git-ignored):
  payments.json  fee payer + the payments service's DELEGATE key (can only spend the sponsor's approved allowance)
  sponsor.json   the sponsor's wallet. Signs ApproveChecked here; never loaded by any service.
  merchant.json  the simulated merchant's wallet (receives payments; signs refunds)
  config.json    public addresses: mint, token accounts, cap
Token: "VeriPay Test GEL", 6 decimals, 1 token = 1 GEL.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from solders.keypair import Keypair
from solders.pubkey import Pubkey
from solders.system_program import CreateAccountParams, create_account
from spl.token.constants import TOKEN_PROGRAM_ID
from spl.token.instructions import (approve_checked, create_associated_token_account, get_associated_token_address,
                                    initialize_mint2, mint_to_checked)
from spl.token.models import ApproveCheckedParams, InitializeMint2Params, MintToCheckedParams

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from payments.rails.solana_devnet import DECIMALS, KEYS, Rpc  # noqa: E402

RPC = "https://api.devnet.solana.com"
UNIT = 10 ** DECIMALS


def keypair(name: str) -> Keypair:
    p = KEYS / f"{name}.json"
    if p.exists():
        return Keypair.from_bytes(bytes(json.loads(p.read_text())))
    kp = Keypair()
    p.write_text(json.dumps(list(bytes(kp))))
    return kp


async def run(rpc: Rpc, payer: Keypair, signers: list[Keypair], ixs: list) -> str:
    sig, raw = await rpc.send(payer, signers, ixs)
    await rpc.broadcast(raw)
    for _ in range(60):
        st = (await rpc.call("getSignatureStatuses", [sig]))["value"][0]
        if st and st.get("confirmationStatus") in ("confirmed", "finalized"):
            if st.get("err"):
                raise SystemExit(f"tx failed: {st['err']}")
            return sig
        await asyncio.sleep(1)
    raise SystemExit(f"tx not confirmed: {sig}")


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cap", type=float, default=150)
    ap.add_argument("--fund", type=float, default=300)
    args = ap.parse_args()
    KEYS.mkdir(parents=True, exist_ok=True)
    rpc = Rpc(RPC)
    await rpc.ensure_devnet()
    payer, sponsor, merchant = keypair("payments"), keypair("sponsor"), keypair("merchant")
    print("payments key (fee payer + delegate):", payer.pubkey())
    bal = (await rpc.call("getBalance", str(payer.pubkey()), {"commitment": "confirmed"}))["value"]
    if bal < 50_000_000:
        try:
            await rpc.call("requestAirdrop", str(payer.pubkey()), 1_000_000_000)
        except Exception as e:
            sys.exit(f"Airdrop refused ({e}).\nFund {payer.pubkey()} with devnet SOL at https://faucet.solana.com and rerun.")
        for _ in range(40):
            bal = (await rpc.call("getBalance", str(payer.pubkey()), {"commitment": "confirmed"}))["value"]
            if bal >= 50_000_000:
                break
            await asyncio.sleep(1)
        else:
            sys.exit(f"Airdrop not received. Fund {payer.pubkey()} at https://faucet.solana.com and rerun.")
    print("fee payer SOL:", bal / 1e9)

    cfg_path = KEYS / "config.json"
    cfg = json.loads(cfg_path.read_text()) if cfg_path.exists() else {}
    if not cfg.get("mint"):
        mint = keypair("mint")
        rent = await rpc.call("getMinimumBalanceForRentExemption", 82)
        sig = await run(rpc, payer, [payer, mint], [
            create_account(CreateAccountParams(from_pubkey=payer.pubkey(), to_pubkey=mint.pubkey(), lamports=rent,
                                               space=82, owner=TOKEN_PROGRAM_ID)),
            initialize_mint2(InitializeMint2Params(decimals=DECIMALS, program_id=TOKEN_PROGRAM_ID, mint=mint.pubkey(),
                                                   mint_authority=payer.pubkey())),
        ])
        print("mint created:", sig)
        sponsor_ata = get_associated_token_address(sponsor.pubkey(), mint.pubkey())
        merchant_ata = get_associated_token_address(merchant.pubkey(), mint.pubkey())
        sig = await run(rpc, payer, [payer], [
            create_associated_token_account(payer.pubkey(), sponsor.pubkey(), mint.pubkey()),
            create_associated_token_account(payer.pubkey(), merchant.pubkey(), mint.pubkey()),
            mint_to_checked(MintToCheckedParams(program_id=TOKEN_PROGRAM_ID, mint=mint.pubkey(), dest=sponsor_ata,
                                                mint_authority=payer.pubkey(), amount=int(args.fund * UNIT), decimals=DECIMALS)),
        ])
        print("accounts + funding:", sig)
        cfg = {"rpc": RPC, "mint": str(mint.pubkey()), "token_name": "VeriPay Test GEL", "decimals": DECIMALS,
               "payments_delegate": str(payer.pubkey()), "sponsor": str(sponsor.pubkey()), "sponsor_ata": str(sponsor_ata),
               "merchant": str(merchant.pubkey()), "merchant_ata": str(merchant_ata)}
    # The sponsor sets the on-chain cap: the payments key can move at most this much from the sponsor's account.
    sig = await run(rpc, payer, [payer, sponsor], [
        approve_checked(ApproveCheckedParams(program_id=TOKEN_PROGRAM_ID, source=Pubkey.from_string(cfg["sponsor_ata"]),
                                             mint=Pubkey.from_string(cfg["mint"]), delegate=payer.pubkey(),
                                             owner=sponsor.pubkey(), amount=int(args.cap * UNIT), decimals=DECIMALS)),
    ])
    cfg["cap_gel"], cfg["cap_tx"] = args.cap, sig
    cfg_path.write_text(json.dumps(cfg, indent=2))
    print(json.dumps(cfg, indent=2))
    print(f"\nCap set (ApproveChecked): https://explorer.solana.com/tx/{sig}?cluster=devnet")


if __name__ == "__main__":
    asyncio.run(main())
