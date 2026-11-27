"""Outbox transactionnel : l'événement est écrit DANS la même transaction que le changement
d'état. Si la transaction est annulée (rollback), l'événement disparaît avec elle : aucun webhook
ne peut partir pour un paiement annulé. Le worker publie ensuite depuis la table."""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.ids import new_id
from app.observability import current_request_id

ALLOWED_EVENTS = frozenset(
    {
        "payment.succeeded",
        "payment.failed",
        "payment.expired",
        "refund.succeeded",
        "payout.paid",
    }
)


async def emit_event(
    session: AsyncSession,
    merchant_id: str,
    livemode: bool,
    event_type: str,
    obj: dict[str, Any],
) -> str:
    event_id = new_id("evt")
    payload = {
        "id": event_id,
        "object": "event",
        "type": event_type,
        "livemode": livemode,
        "created_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        "data": {"object": obj},
    }
    import json

    await session.execute(
        text(
            "INSERT INTO outbox_events (id, merchant_id, livemode, type, payload, request_id) "
            "VALUES (:i, :m, :l, :t, CAST(:p AS jsonb), :r)"
        ),
        {
            "i": event_id,
            "m": merchant_id,
            "l": livemode,
            "t": event_type,
            "p": json.dumps(payload),
            "r": current_request_id(),
        },
    )
    await fan_out(session, event_id, merchant_id, livemode, event_type)
    return event_id


async def fan_out(
    session: AsyncSession, event_id: str, merchant_id: str, livemode: bool, event_type: str
) -> None:
    """Une livraison par endpoint abonné (écrite dans la même transaction)."""
    await session.execute(
        text(
            "INSERT INTO webhook_deliveries (event_id, endpoint_id) "
            "SELECT :e, id FROM webhook_endpoints "
            "WHERE merchant_id = :m AND livemode = :l AND enabled "
            "AND (:t = ANY(events) OR '*' = ANY(events)) "
            "ON CONFLICT (event_id, endpoint_id) DO NOTHING"
        ),
        {"e": event_id, "m": merchant_id, "l": livemode, "t": event_type},
    )
