from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from ulid import ULID


class UnbalancedTransactionError(Exception):
    pass


@dataclass(frozen=True)
class EntryIn:
    account: str
    amount: int  # > 0 débit, < 0 crédit


@dataclass(frozen=True)
class LedgerHealth:
    balanced: bool
    total: int
    unbalanced_transactions: int


async def post_transaction(session: AsyncSession, description: str, entries: list[EntryIn]) -> str:
    if len(entries) < 2 or any(e.amount == 0 for e in entries):
        raise UnbalancedTransactionError("need >= 2 non-zero entries")
    if sum(e.amount for e in entries) != 0:
        raise UnbalancedTransactionError("entries must sum to zero")
    tx_id = f"tx_{ULID()}"
    await session.execute(
        text("INSERT INTO ledger_transactions (id, description) VALUES (:id, :d)"),
        {"id": tx_id, "d": description},
    )
    for e in entries:
        await session.execute(
            text(
                "INSERT INTO ledger_entries (transaction_id, account, amount) VALUES (:t, :a, :m)"
            ),
            {"t": tx_id, "a": e.account, "m": e.amount},
        )
    return tx_id


async def get_balance(session: AsyncSession, account: str) -> int:
    result = await session.execute(
        text("SELECT COALESCE(SUM(amount), 0) FROM ledger_entries WHERE account = :a"),
        {"a": account},
    )
    return int(result.scalar_one())


async def ledger_health(session: AsyncSession) -> LedgerHealth:
    total = int(
        (
            await session.execute(text("SELECT COALESCE(SUM(amount), 0) FROM ledger_entries"))
        ).scalar_one()
    )
    bad = int(
        (
            await session.execute(
                text(
                    "SELECT COUNT(*) FROM ("
                    "SELECT transaction_id FROM ledger_entries "
                    "GROUP BY transaction_id HAVING SUM(amount) <> 0) t"
                )
            )
        ).scalar_one()
    )
    return LedgerHealth(
        balanced=(total == 0 and bad == 0), total=total, unbalanced_transactions=bad
    )
