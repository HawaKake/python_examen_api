from datetime import UTC, date, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.worker import run_daily_jobs

EMPTY = "operator_ref,reference,amount,status\n"


async def empty_fetcher(operator: str, day: date) -> str:
    return EMPTY


async def test_daily_jobs_run_once_per_day_after_1am(session: AsyncSession) -> None:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    before = datetime(2026, 11, 27, 0, 30, tzinfo=UTC)
    after = datetime(2026, 11, 27, 1, 5, tzinfo=UTC)
    assert await run_daily_jobs(factory, empty_fetcher, before) == []
    assert await run_daily_jobs(factory, empty_fetcher, after) == ["reconcile", "settle"]
    assert await run_daily_jobs(factory, empty_fetcher, after) == []  # déjà fait aujourd'hui
    day = (await session.execute(text("SELECT day FROM reconciliations"))).scalar_one()
    assert day == date(2026, 11, 26)  # rapprochement de la VEILLE
    nxt = datetime(2026, 11, 28, 3, 0, tzinfo=UTC)
    assert await run_daily_jobs(factory, empty_fetcher, nxt) == ["reconcile", "settle"]
    await engine.dispose()
