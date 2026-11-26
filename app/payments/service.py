import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import AuthContext
from app.domain.fees import compute_fee
from app.domain.payer import mask_phone
from app.domain.state_machine import Event, InvalidTransitionError, Status, next_status
from app.errors import ApiError, not_found
from app.ids import new_id
from app.operators_client.client import OperatorGateway
from app.operators_client.routing import rank_operators
from app.payments.schemas import PaymentIntentIn, PaymentIntentOut

COLUMNS = (
    "id, livemode, amount, currency, fee, net, status, payer_phone, operator, "
    "amount_refunded, metadata, created_at, expires_at, merchant_id"
)


def to_out(row: Any) -> PaymentIntentOut:
    return PaymentIntentOut(
        id=row["id"],
        livemode=row["livemode"],
        amount=row["amount"],
        currency=row["currency"],
        fee=row["fee"],
        net=row["net"],
        status=row["status"],
        payer_phone=mask_phone(row["payer_phone"]),
        operator=row["operator"],
        amount_refunded=row["amount_refunded"],
        metadata=row["metadata"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
    )


async def create_intent(
    session: AsyncSession, auth: AuthContext, data: PaymentIntentIn
) -> PaymentIntentOut:
    fee = compute_fee(data.amount)
    intent_id = new_id("pi")
    row = (
        (
            await session.execute(
                text(
                    "INSERT INTO payment_intents (id, merchant_id, livemode, amount, currency, fee, "
                    "net, status, payer_phone, metadata, expires_at) "
                    "VALUES (:id, :m, :l, :a, 'XOF', :f, :n, 'created', :p, CAST(:md AS jsonb), "
                    "now() + interval '15 minutes') RETURNING " + COLUMNS
                ),
                {
                    "id": intent_id,
                    "m": auth.merchant_id,
                    "l": auth.livemode,
                    "a": data.amount,
                    "f": fee,
                    "n": data.amount - fee,
                    "p": data.payer_phone,
                    "md": json.dumps(data.metadata),
                },
            )
        )
        .mappings()
        .one()
    )
    await record_event(session, intent_id, None, Status.CREATED, "intent_created", "merchant")
    return to_out(row)


async def record_event(
    session: AsyncSession, intent_id: str, old: Status | None, new: Status, cause: str, actor: str
) -> None:
    await session.execute(
        text(
            "INSERT INTO payment_events (intent_id, old_state, new_state, cause, actor) "
            "VALUES (:i, :o, :n, :c, :a)"
        ),
        {"i": intent_id, "o": old.value if old else None, "n": new.value, "c": cause, "a": actor},
    )


async def get_intent_row(
    session: AsyncSession, auth: AuthContext, intent_id: str, lock: bool = False
) -> Any:
    """XG-12 / BOLA : filtre marchand + environnement ; sinon 404 (jamais 403)."""
    row = (
        (
            await session.execute(
                text(
                    f"SELECT {COLUMNS} FROM payment_intents "
                    "WHERE id = :i AND merchant_id = :m AND livemode = :l"
                    + (" FOR UPDATE" if lock else "")
                ),
                {"i": intent_id, "m": auth.merchant_id, "l": auth.livemode},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise not_found("payment_intent")
    return row


async def apply_event(
    session: AsyncSession, row: Any, event: Event, cause: str, actor: str
) -> Status:
    """Applique une transition (ligne déjà verrouillée FOR UPDATE) + historise."""
    old = Status(row["status"])
    try:
        new = next_status(old, event)
    except InvalidTransitionError as exc:
        raise ApiError(409, "invalid_transition", "Invalid transition", str(exc)) from None
    await session.execute(
        text(
            "UPDATE payment_intents SET status = :s, updated_at = now(), version = version + 1 "
            "WHERE id = :i"
        ),
        {"s": new.value, "i": row["id"]},
    )
    await record_event(session, row["id"], old, new, cause, actor)
    return new


async def cancel_intent(
    session: AsyncSession, auth: AuthContext, intent_id: str
) -> PaymentIntentOut:
    row = await get_intent_row(session, auth, intent_id, lock=True)
    await apply_event(session, row, Event.CANCEL, "canceled_by_merchant", "merchant")
    fresh = await get_intent_row(session, auth, intent_id)
    return to_out(fresh)


async def list_intents(
    session: AsyncSession,
    auth: AuthContext,
    status: str | None,
    limit: int,
    starting_after: str | None,
) -> tuple[list[PaymentIntentOut], bool]:
    limit = max(1, min(limit, 100))  # API4 : plafonné à 100
    rows = (
        (
            await session.execute(
                text(
                    f"SELECT {COLUMNS} FROM payment_intents "
                    "WHERE merchant_id = :m AND livemode = :l "
                    "AND (CAST(:s AS text) IS NULL OR status = :s) "
                    "AND (CAST(:c AS text) IS NULL OR id < :c) "
                    "ORDER BY id DESC LIMIT :n"
                ),
                {
                    "m": auth.merchant_id,
                    "l": auth.livemode,
                    "s": status,
                    "c": starting_after,
                    "n": limit + 1,
                },
            )
        )
        .mappings()
        .all()
    )
    return [to_out(r) for r in rows[:limit]], len(rows) > limit


MAX_PROCESSING_PER_PAYER = 3  # XG-14


async def confirm_intent(
    session: AsyncSession,
    auth: AuthContext,
    intent_id: str,
    gateway: OperatorGateway,
    request_id: str | None = None,
) -> PaymentIntentOut:
    row = await get_intent_row(session, auth, intent_id, lock=True)
    # Valide la transition AVANT tout appel externe (409 si non autorisée).
    try:
        next_status(Status(row["status"]), Event.CONFIRM)
    except InvalidTransitionError as exc:
        raise ApiError(409, "invalid_transition", "Invalid transition", str(exc)) from None
    expired = (
        await session.execute(
            text("SELECT expires_at <= now() FROM payment_intents WHERE id = :i"),
            {"i": intent_id},
        )
    ).scalar_one()
    if expired:
        raise ApiError(409, "invalid_transition", "Invalid transition", "payment intent expired")

    # XG-14 : verrou consultatif par payeur pour que deux confirmations simultanées ne passent pas.
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtext(:p))"), {"p": row["payer_phone"]}
    )
    processing = (
        await session.execute(
            text(
                "SELECT count(*) FROM payment_intents "
                "WHERE payer_phone = :p AND livemode = :l AND status = 'processing'"
            ),
            {"p": row["payer_phone"], "l": auth.livemode},
        )
    ).scalar_one()
    if processing >= MAX_PROCESSING_PER_PAYER:
        raise ApiError(
            429,
            "too_many_processing",
            "Too many requests",
            "This payer already has 3 payments in progress",
            {"Retry-After": "30"},
        )

    candidates = await rank_operators(session, row["payer_phone"])
    result = await gateway.charge_with_failover(
        candidates, intent_id, row["payer_phone"], row["amount"], request_id
    )
    if result is None:
        # Aucun opérateur n'a rien accepté : rien n'est débité, l'intent reste `created`.
        raise ApiError(
            503,
            "operator_unavailable",
            "Service unavailable",
            "No payment operator is currently available",
            {"Retry-After": "30"},
        )
    await session.execute(
        text("UPDATE payment_intents SET operator = :o, operator_ref = :r WHERE id = :i"),
        {"o": result.operator, "r": result.operator_ref, "i": intent_id},
    )
    await apply_event(session, row, Event.CONFIRM, f"confirmed_via_{result.operator}", "merchant")
    return to_out(await get_intent_row(session, auth, intent_id))


async def intent_snapshot(session: AsyncSession, intent_id: str) -> dict[str, Any]:
    row = (
        (
            await session.execute(
                text(f"SELECT {COLUMNS} FROM payment_intents WHERE id = :i"), {"i": intent_id}
            )
        )
        .mappings()
        .one()
    )
    return to_out(row).model_dump(mode="json")


async def expire_due_intents(session: AsyncSession, limit: int = 100) -> int:
    """XG-07 : created/processing sans issue après 15 min -> expired (worker)."""
    from app.events import emit_event

    rows = (
        (
            await session.execute(
                text(
                    "SELECT id, status, merchant_id, livemode FROM payment_intents "
                    "WHERE status IN ('created','processing') AND expires_at <= now() "
                    "ORDER BY expires_at LIMIT :n FOR UPDATE SKIP LOCKED"
                ),
                {"n": limit},
            )
        )
        .mappings()
        .all()
    )
    for row in rows:
        await apply_event(session, row, Event.EXPIRE, "expired_after_15_minutes", "system")
        await emit_event(
            session,
            row["merchant_id"],
            row["livemode"],
            "payment.expired",
            await intent_snapshot(session, row["id"]),
        )
    await session.commit()
    return len(rows)
