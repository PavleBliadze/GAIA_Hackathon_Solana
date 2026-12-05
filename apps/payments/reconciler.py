"""Lifespan-owned worker; provider calls run off the ASGI event loop."""
import asyncio
import logging

from .service import Payments

logger = logging.getLogger(__name__)


async def run(service: Payments, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.to_thread(service.reconcile)
        except Exception:
            # Keep polling after transient local failures. Never log provider data/tokens.
            logger.error("Payments reconciliation failed; retrying on next tick")
        try:
            await asyncio.wait_for(stop.wait(), timeout=3)
        except TimeoutError:
            pass
