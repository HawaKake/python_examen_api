from datetime import date
from typing import Any

from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import AuthContext
from app.dates import day_start
from app.errors import ApiError
from app.events import emit_event
from app.ids import new_id
from app.ledger.accounts import acct
from app.ledger.service import EntryIn, post_transaction


class Balance(BaseModel):
    object: str = "balance"
    livemode: bool
    currency: str = "XOF"
    pending: int
    available: int
    paid_out: int


class PayoutOut(BaseModel):
    id: str
    object: str = "payout"
    amount: int
    currency: str
    status: str
    livemode: bool
    created_at: Any


async def _credit_balance(session: AsyncSession, account: str) -> int:
    total = (
        await session.execute(
            text("SELECT COALESCE(SUM(amount), 0) FROM ledger_entries WHERE account = :a"),
            {"a": account},
        )
    ).scalar_one()
    return -int(total)  # crédit = négatif dans le ledger


async def get_balance(session: AsyncSession, auth: AuthContext) -> Balance:
    m, live = auth.merchant_id, auth.livemode
    return Balance(
        livemode=live,
        pending=await _credit_balance(session, acct(f"merchant_pending:{m}", live)),
        available=await _credit_balance(session, acct(f"merchant_available:{m}", live)),
        paid_out=await _credit_balance(session, acct(f"merchant_payout:{m}", live)),
    )


async def create_payout(session: AsyncSession, auth: AuthContext) -> PayoutOut:
    await session.execute(  # sérialise les mouvements de solde du marchand
        text("SELECT 1 FROM merchants WHERE id = :m FOR UPDATE"), {"m": auth.merchant_id}
    )
    available = await _credit_balance(
        session, acct(f"merchant_available:{auth.merchant_id}", auth.livemode)
    )
    if available <= 0:
        raise ApiError(409, "nothing_to_payout", "Conflict", "No available balance to pay out")
    payout_id = new_id("po")
    await post_transaction(
        session,
        f"payout {payout_id}",
        [
            EntryIn(acct(f"merchant_available:{auth.merchant_id}", auth.livemode), available),
            EntryIn(acct(f"merchant_payout:{auth.merchant_id}", auth.livemode), -available),
        ],
    )
    created = (
        await session.execute(
            text(
                "INSERT INTO payouts (id, merchant_id, livemode, amount) "
                "VALUES (:i, :m, :l, :a) RETURNING created_at"
            ),
            {"i": payout_id, "m": auth.merchant_id, "l": auth.livemode, "a": available},
        )
    ).scalar_one()
    out = PayoutOut(
        id=payout_id,
        amount=available,
        currency="XOF",
        status="paid",
        livemode=auth.livemode,
        created_at=created,
    )
    await emit_event(
        session, auth.merchant_id, auth.livemode, "payout.paid", out.model_dump(mode="json")
    )
    return out


async def run_settlement(session: AsyncSession, as_of: date) -> dict[str, int]:
    """Règlement T+1 : les paiements réussis AVANT `as_of` (jour J < J+1), rapprochés sans écart,
    passent de merchant_pending à merchant_available. Idempotent (settled_at)."""
    merchants = (
        await session.execute(
            text(
                "SELECT DISTINCT merchant_id, livemode FROM payment_intents "
                "WHERE reconciled_at IS NOT NULL AND settled_at IS NULL "
                "AND succeeded_at < CAST(:d AS timestamp) AT TIME ZONE 'Africa/Dakar' "
                "ORDER BY merchant_id"
            ),
            {"d": day_start(as_of)},
        )
    ).all()
    settled = moved = 0
    for merchant_id, live in merchants:
        await session.execute(
            text("SELECT 1 FROM merchants WHERE id = :m FOR UPDATE"), {"m": merchant_id}
        )
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT id, net, amount_refunded FROM payment_intents "
                        "WHERE merchant_id = :m AND livemode = :l AND reconciled_at IS NOT NULL "
                        "AND settled_at IS NULL "
                        "AND succeeded_at < CAST(:d AS timestamp) AT TIME ZONE 'Africa/Dakar' "
                        "ORDER BY id FOR UPDATE"
                    ),
                    {"m": merchant_id, "l": live, "d": day_start(as_of)},
                )
            )
            .mappings()
            .all()
        )
        pending = await _credit_balance(session, acct(f"merchant_pending:{merchant_id}", live))
        for r in rows:
            # Un remboursement a déjà consommé une partie du solde : on ne règle que le reste,
            # sans jamais dépasser le solde pending réel (le ledger ne peut pas devenir négatif).
            amount = min(max(r["net"] - r["amount_refunded"], 0), max(pending, 0))
            if amount > 0:
                await post_transaction(
                    session,
                    f"settlement {r['id']}",
                    [
                        EntryIn(acct(f"merchant_pending:{merchant_id}", live), amount),
                        EntryIn(acct(f"merchant_available:{merchant_id}", live), -amount),
                    ],
                )
                pending -= amount
                moved += amount
            await session.execute(
                text("UPDATE payment_intents SET settled_at = now() WHERE id = :i"),
                {"i": r["id"]},
            )
            settled += 1
        await session.commit()
    return {"settled_intents": settled, "amount_moved": moved}
