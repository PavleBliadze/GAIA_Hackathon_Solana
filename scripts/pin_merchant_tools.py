"""Explicit developer registration of trusted local MCP schemas, never trust-on-first-use."""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from apps.merchant.main import app
from packages.security import object_hash


async def main():
    tools = await app.state.mcp.list_tools()
    pins = {t.name: object_hash({"description": t.description, "inputSchema": t.inputSchema}) for t in tools}
    path = ROOT / "apps/firewall/merchant_tools.json"
    if "--check" in sys.argv:
        assert json.loads(path.read_text(encoding="utf-8")) == pins, "MCP schema drift: review before updating pins"
    else:
        path.write_text(json.dumps(pins, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Verified {len(pins)} code-owned MCP tool pins")


if __name__ == "__main__":
    asyncio.run(main())
