from typing import Any

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import AuthContext
from app.domain.state_machine import Event, InvalidTransitionError, Status, next_status
from app.errors import ApiError
from app.events import emit_event
from app.ids import new_id
from app.ledger.accounts import acct
from app.ledger.service import EntryIn, post_transaction
from app.payments.service import apply_event, get_intent_row, intent_snapshot

REFUND_WINDOW_DAYS = 30  # XG-08


class RefundIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    payment_intent: str = Field(min_length=3, max_length=64)
    amount: StrictInt | None = Field(default=None, ge=1, le=2_000_000)


class RefundOut(BaseModel):
    id: str
    object: str = "refund"
    payment_intent: str
    amount: int
    status: str
    livemode: bool
    created_at: Any


async def _balance(session: AsyncSession, account: str) -> int:
    """Solde créditeur d'un compte marchand (les crédits sont négatifs dans le ledger)."""
    total = (
        await session.execute(
            text("SELECT COALESCE(SUM(amount), 0) FROM ledger_entries WHERE account = :a"),
            {"a": account},
        )
    ).scalar_one()
    return -int(total)


async def create_refund(session: AsyncSession, auth: AuthContext, data: RefundIn) -> RefundOut:
    # Ordre de verrous constant : marchand PUIS intent (évite les deadlocks). Le verrou marchand
    # sérialise tout ce qui modifie ses soldes (XG-11) ; le verrou intent protège XG-09.
    await session.execute(
        text("SELECT 1 FROM merchants WHERE id = :m FOR UPDATE"), {"m": auth.merchant_id}
    )
    row = await get_intent_row(session, auth, data.payment_intent, lock=True)

    status = Status(row["status"])
    try:  # XG-08 : seulement succeeded / partially_refunded
        next_status(status, Event.REFUND_PARTIAL)
    except InvalidTransitionError as exc:
        raise ApiError(409, "invalid_transition", "Invalid transition", str(exc)) from None

    expired = (
        await session.execute(
            text(
                "SELECT succeeded_at IS NULL OR succeeded_at < now() - make_interval(days => :d) "
                "FROM payment_intents WHERE id = :i"
            ),
            {"d": REFUND_WINDOW_DAYS, "i": row["id"]},
        )
    ).scalar_one()
    if expired:
        raise ApiError(
            409,
            "refund_window_expired",
            "Conflict",
            f"Refunds are possible within {REFUND_WINDOW_DAYS} days of success",
        )

    remaining = row["amount"] - row["amount_refunded"]
    amount = data.amount if data.amount is not None else remaining
    if amount > remaining:  # XG-09
        raise ApiError(
            409,
            "refund_exceeds_amount",
            "Conflict",
            f"Refund exceeds refundable amount ({remaining} XOF)",
        )

    available = await _balance(
        session, acct(f"merchant_available:{auth.merchant_id}", auth.livemode)
    )
    pending = await _balance(session, acct(f"merchant_pending:{auth.merchant_id}", auth.livemode))
    if amount > max(available, 0) + max(pending, 0):  # XG-11
        raise ApiError(
            409,
            "insufficient_balance",
            "Conflict",
            "Merchant balance is insufficient for this refund",
        )

    # XG-10 : on rend `amount` au payeur ; la commission Xaalis n'est PAS rendue (xaalis_revenue
    # n'est pas touché). Le marchand supporte donc la commission initiale.
    take_available = min(max(available, 0), amount)
    take_pending = amount - take_available
    entries: list[EntryIn] = []
    if take_available:
        entries.append(
            EntryIn(acct(f"merchant_available:{auth.merchant_id}", auth.livemode), take_available)
        )
    if take_pending:
        entries.append(
            EntryIn(acct(f"merchant_pending:{auth.merchant_id}", auth.livemode), take_pending)
        )
    entries.append(EntryIn(acct(f"operator_clearing:{row['operator']}", auth.livemode), -amount))
    refund_id = new_id("re")
    await post_transaction(session, f"refund {refund_id}", entries)

    full = amount == remaining
    await session.execute(
        text("UPDATE payment_intents SET amount_refunded = amount_refunded + :a WHERE id = :i"),
        {"a": amount, "i": row["id"]},
    )
    await apply_event(
        session, row, Event.REFUND_FULL if full else Event.REFUND_PARTIAL, "refund", "merchant"
    )
    created = (
        await session.execute(
            text(
                "INSERT INTO refunds (id, intent_id, merchant_id, livemode, amount) "
                "VALUES (:i, :p, :m, :l, :a) RETURNING created_at"
            ),
            {
                "i": refund_id,
                "p": row["id"],
                "m": auth.merchant_id,
                "l": auth.livemode,
                "a": amount,
            },
        )
    ).scalar_one()
    out = RefundOut(
        id=refund_id,
        payment_intent=row["id"],
        amount=amount,
        status="succeeded",
        livemode=auth.livemode,
        created_at=created,
    )
    await emit_event(
        session,
        auth.merchant_id,
        auth.livemode,
        "refund.succeeded",
        {**out.model_dump(mode="json"), "intent": await intent_snapshot(session, row["id"])},
    )
    return out
