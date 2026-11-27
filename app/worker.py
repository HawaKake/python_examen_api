"""Worker : expiration des intents (XG-07) et envoi/relance des webhooks.

Lancé avec : python -m app.worker
"""

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import SessionLocal
from app.payments.service import expire_due_intents
from app.payouts.service import run_settlement
from app.reconciliation.service import StatementFetcher, http_statement_fetcher, reconcile_day
from app.webhooks.delivery import deliver_due

log = logging.getLogger("worker")


DAILY_JOBS_HOUR_UTC = 1  # 01h00 à Dakar (UTC+0, pas d'heure d'été : XG-15)


async def _claim(session: AsyncSession, name: str, day: object) -> bool:
    """Un job ne tourne qu'une fois par jour, même avec plusieurs workers (clé primaire)."""
    row = (
        await session.execute(
            text(
                "INSERT INTO job_runs (name, run_date) VALUES (:n, :d) "
                "ON CONFLICT DO NOTHING RETURNING 1"
            ),
            {"n": name, "d": day},
        )
    ).first()
    await session.commit()
    return row is not None


async def run_daily_jobs(
    factory: async_sessionmaker[AsyncSession], fetcher: StatementFetcher, now: datetime
) -> list[str]:
    """Chaque nuit : rapprochement de la veille, puis règlement T+1."""
    if now.hour < DAILY_JOBS_HOUR_UTC:
        return []
    today = now.date()
    ran: list[str] = []
    for name in ("reconcile", "settle"):
        async with factory() as session:
            if not await _claim(session, name, today):
                continue
            try:
                if name == "reconcile":
                    await reconcile_day(session, today - timedelta(days=1), fetcher)
                else:
                    await run_settlement(session, today)
            except Exception:
                log.exception("daily job %s failed", name)
                await session.rollback()
                await session.execute(
                    text("DELETE FROM job_runs WHERE name = :n AND run_date = :d"),
                    {"n": name, "d": today},
                )
                await session.commit()
                break  # on réessaiera au prochain passage ; le règlement attend le rapprochement
            ran.append(name)
    return ran


async def tick(http: httpx.AsyncClient) -> int:
    async with SessionLocal() as session:
        expired = await expire_due_intents(session)
    sent = await deliver_due(SessionLocal, http)
    return expired + sent


async def run_forever(poll_seconds: float = 1.0) -> None:
    last_daily = 0.0
    async with httpx.AsyncClient(timeout=5.0, follow_redirects=False) as http:
        while True:
            try:
                busy = await tick(http)
                if time.monotonic() - last_daily > 60:
                    last_daily = time.monotonic()
                    await run_daily_jobs(SessionLocal, http_statement_fetcher, datetime.now(UTC))
            except Exception:  # noqa: BLE001
                log.exception("worker tick failed")
                busy = 0
            if not busy:
                await asyncio.sleep(poll_seconds)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    asyncio.run(run_forever())
