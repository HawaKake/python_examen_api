import asyncio

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings as app_settings
from app.ledger.postings import payment_succeeded_entries
from app.ledger.service import (
    EntryIn,
    UnbalancedTransactionError,
    get_balance,
    ledger_health,
    post_transaction,
)


def payment_entries(amount: int) -> list[EntryIn]:
    return payment_succeeded_entries("gopay", "m_1", amount)


async def test_xg16_payment_example(session: AsyncSession) -> None:
    await post_transaction(session, "payment", payment_entries(10_000))
    await session.commit()
    assert await get_balance(session, "merchant_pending:m_1") == -9_820
    assert await get_balance(session, "xaalis_revenue") == -180
    assert (await ledger_health(session)).balanced


async def test_xg16_python_rejects_unbalanced(session: AsyncSession) -> None:
    with pytest.raises(UnbalancedTransactionError):
        await post_transaction(session, "bad", [EntryIn("a", 100), EntryIn("b", -50)])


async def test_xg16_db_rejects_unbalanced_even_if_python_bypassed(session: AsyncSession) -> None:
    await session.execute(
        text("INSERT INTO ledger_transactions (id, description) VALUES ('tx_x', 'bad')")
    )
    await session.execute(
        text("INSERT INTO ledger_entries (transaction_id, account, amount) VALUES ('tx_x','a',100)")
    )
    with pytest.raises(DBAPIError):
        await session.commit()


async def test_xg16_entries_cannot_be_updated_or_deleted(session: AsyncSession) -> None:
    await post_transaction(session, "payment", payment_entries(10_000))
    await session.commit()
    with pytest.raises(DBAPIError):
        await session.execute(text("UPDATE ledger_entries SET amount = 1"))
    await session.rollback()
    with pytest.raises(DBAPIError):
        await session.execute(text("DELETE FROM ledger_entries"))


async def _random_payments(amounts: list[int]) -> None:
    engine = create_async_engine(app_settings.database_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE ledger_entries, ledger_transactions"))
    async with AsyncSession(engine) as s:
        for amount in amounts:
            await post_transaction(s, "payment", payment_entries(amount))
            await s.commit()
        health = await ledger_health(s)
        assert health.balanced
        assert health.total == 0
    await engine.dispose()


@settings(max_examples=25, deadline=None)
@given(st.lists(st.integers(min_value=100, max_value=2_000_000), min_size=1, max_size=20))
def test_xg16_ledger_balanced_after_random_operations(amounts: list[int]) -> None:
    asyncio.run(_random_payments(amounts))
