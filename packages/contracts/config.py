"""Per-service configuration. A service loads ONLY secrets/<its name>/ and secrets/public/.

Non-secret settings (ports, base URLs, feature flags) and third-party API keys come from .env.
"""
from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SECRETS = ROOT / "secrets"
DATA = Path(os.environ.get("VERIPAY_DATA_DIR") or os.environ.get("OJAKHI_DATA_DIR") or ROOT / "data")

PORTS = {"gateway": 8000, "agent": 8101, "merchant": 8102, "wall": 8103, "payments": 8104, "firewall": 8105}

# Flitt public sandbox test merchant (documented by Flitt; not a secret). Payments refuses any other.
FLITT_SANDBOX_MERCHANT_ID = 1549901
FLITT_API_BASE = "https://pay.flitt.com/api"


def _load_dotenv() -> None:
    # Explicit process settings win, then the app file, then the workspace file.
    # Empty template values must not hide a configured workspace key.
    for path in (ROOT / ".env", ROOT.parent / ".env"):
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip().strip('"').strip("'")
            if v:
                os.environ.setdefault(k.strip(), v)


_load_dotenv()

# Catalog + personas. Tests point this at tests/fixtures (the frozen fictional catalog).
FIXTURES = Path(os.environ.get("VERIPAY_FIXTURES") or os.environ.get("OJAKHI_FIXTURES") or ROOT / "fixtures")

# Corporate TLS interception on dev machines: trust the OS certificate store.
try:  # pragma: no cover
    import truststore

    truststore.inject_into_ssl()
except Exception:  # noqa: BLE001
    pass


def env(name: str, default: str | None = None) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else default


def service_url(name: str) -> str:
    return env(f"OJK_{name.upper()}_URL", f"http://127.0.0.1:{PORTS[name]}")


def public_base_url() -> str:
    """Browser-facing origin (gateway). Set PUBLIC_BASE_URL to the tunnel URL when using a phone."""
    return env("PUBLIC_BASE_URL", f"http://localhost:{PORTS['gateway']}").rstrip("/")


class ServiceSecrets:
    """Secrets of exactly one service."""

    def __init__(self, service: str):
        self.service = service
        self.dir = SECRETS / service

    def _read(self, name: str) -> str:
        p = self.dir / name
        if not p.exists():
            raise RuntimeError(f"missing {p}; run: python scripts/gen_keys.py")
        return p.read_text(encoding="utf-8").strip()

    @property
    def service_token(self) -> str:
        return self._read("service_token")

    @property
    def allowed_callers(self) -> dict[str, str]:
        return json.loads(self._read("allowed_callers.json"))

    def signing_key(self) -> dict:
        return json.loads(self._read("signing_key.json"))

    def json(self, name: str) -> dict:
        return json.loads(self._read(name))

    def text(self, name: str) -> str:
        return self._read(name)


@lru_cache
def public_keys() -> dict[str, dict[str, str]]:
    """{"merchant": {kid: pub}, "wall": {kid: pub}} — pinned verification keys."""
    p = SECRETS / "public" / "keys.json"
    if not p.exists():
        raise RuntimeError("missing secrets/public/keys.json; run: python scripts/gen_keys.py")
    return json.loads(p.read_text(encoding="utf-8"))


def db_path(service: str) -> Path:
    DATA.mkdir(exist_ok=True)
    return DATA / f"{service}.db"
