"""Sandbox-only Flitt JSON rail. No automatic retries of money-moving requests."""
from __future__ import annotations

from typing import Protocol

import httpx

from packages.contracts.config import FLITT_API_BASE, FLITT_SANDBOX_MERCHANT_ID
from packages.security import flitt_signature, flitt_verify


class FlittError(Exception):
    """An untrusted/missing response; dispatch may have reached the provider."""


class SandboxRefused(FlittError):
    pass


class PaymentRail(Protocol):
    def guard(self) -> None: ...
    def checkout(self, **params) -> dict: ...
    def recurring(self, **params) -> dict: ...
    def status(self, order_id: str) -> dict: ...
    def reverse(self, order_id: str, amount: int, comment: str) -> dict: ...


class FlittClient:
    def __init__(self, credentials: dict, *, transport: httpx.BaseTransport | None = None):
        self.credentials = credentials
        self.transport = transport
        self.guard()

    def guard(self) -> None:
        c = self.credentials
        if (type(c.get("merchant_id")) is not int
                or c["merchant_id"] != FLITT_SANDBOX_MERCHANT_ID
                or c.get("secret") != "test" or c.get("mode") != "sandbox"):
            raise SandboxRefused("production_credentials_refused")

    def request(self, path: str, params: dict, *, signed: bool = True) -> dict:
        self.guard()
        params = {**params, "merchant_id": FLITT_SANDBOX_MERCHANT_ID}
        params["signature"] = flitt_signature("test", params)
        try:
            with httpx.Client(transport=self.transport, timeout=15, follow_redirects=False) as client:
                response = client.post(FLITT_API_BASE + path, json={"request": params})
                response.raise_for_status()
                body = response.json()
            data = body.get("response") if isinstance(body, dict) else None
            if not isinstance(data, dict):
                raise FlittError("invalid_provider_response")
            # Flitt signs status/recurring/reverse responses. /checkout/url returns an UNSIGNED link only:
            # accepted because it moves no money; payment state is always confirmed via a signed /status call.
            if (signed or "signature" in data) and not flitt_verify("test", data):
                raise FlittError("invalid_provider_signature")
            return data
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            # Never include provider bodies, request parameters or rectokens in errors.
            raise FlittError("provider_response_unavailable") from exc

    def checkout(self, **params) -> dict:
        return self.request("/checkout/url", params, signed=False)

    def recurring(self, **params) -> dict:
        return self.request("/recurring", params)

    def status(self, order_id: str) -> dict:
        return self.request("/status/order_id", {"order_id": order_id})

    def reverse(self, order_id: str, amount: int, comment: str = "VeriPay sandbox refund") -> dict:
        return self.request("/reverse/order_id", {
            "order_id": order_id, "amount": amount, "currency": "GEL", "comment": comment,
        })


def redacted(data):
    """For smoke evidence only. Signature strings can contain the entire rectoken."""
    if isinstance(data, dict):
        return {
            key: (str(value)[:4] + "…" if key == "rectoken" and value else redacted(value))
            for key, value in data.items()
            if key not in {"signature", "response_signature_string"}
        }
    if isinstance(data, list):
        return [redacted(value) for value in data]
    return data
