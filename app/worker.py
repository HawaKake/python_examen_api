"""Worker : expiration des intents (XG-07) et envoi/relance des webhooks.

Lancé avec : python -m app.worker
"""

import asyncio
import logging

import httpx

from app.db import SessionLocal
from app.payments.service import expire_due_intents
from app.webhooks.delivery import deliver_due

log = logging.getLogger("worker")


async def tick(http: httpx.AsyncClient) -> int:
    async with SessionLocal() as session:
        expired = await expire_due_intents(session)
    sent = await deliver_due(SessionLocal, http)
    return expired + sent


async def run_forever(poll_seconds: float = 1.0) -> None:
    async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as http:
        while True:
            try:
                busy = await tick(http)
            except Exception:  # noqa: BLE001
                log.exception("worker tick failed")
                busy = 0
            if not busy:
                await asyncio.sleep(poll_seconds)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_forever())
