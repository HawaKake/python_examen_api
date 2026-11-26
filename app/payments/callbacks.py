"""Callbacks entrants des opérateurs : signature, déduplication, traitement idempotent."""

import hashlib
import hmac
import json
from typing import Any, Literal
from urllib.parse import parse_qsl

from fastapi import APIRouter, Request
from pydantic import BaseModel, ValidationError
from sqlalchemy import text

from app.auth import Session
from app.config import settings
from app.domain.state_machine import Event, Status
from app.errors import ApiError, ProblemDetails
from app.events import emit_event
from app.ledger.postings import payment_succeeded_entries
from app.ledger.service import post_transaction
from app.payments.service import apply_event, intent_snapshot

router = APIRouter(tags=["operators"])
OperatorName = Literal["gopay", "teranga", "ndiaga"]


class CallbackPayload(BaseModel):
    operator_ref: str
    reference: str
    status: Literal["success", "failed"]
    amount: int


class CallbackAck(BaseModel):
    status: str


def verify_operator_signature(body: bytes, signature: str | None) -> bool:
    if not signature:
        return False
    expected = hmac.new(settings.operator_secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), signature.encode())


def parse_payload(content_type: str, body: bytes) -> CallbackPayload:
    try:
        data: Any
        if content_type.startswith("application/x-www-form-urlencoded"):
            data = dict(parse_qsl(body.decode()))
        else:
            data = json.loads(body)
        return CallbackPayload.model_validate(data)
    except (ValueError, ValidationError):
        raise ApiError(400, "invalid_callback", "Bad request", "Malformed callback") from None


@router.post(
    "/v1/operators/{operator}/callback",
    response_model=CallbackAck,
    responses={401: {"model": ProblemDetails}, 400: {"model": ProblemDetails}},
)
async def operator_callback(
    operator: OperatorName, request: Request, session: Session
) -> CallbackAck:
    body = await request.body()
    if not verify_operator_signature(body, request.headers.get("x-operator-signature")):
        raise ApiError(401, "invalid_signature", "Unauthorized", "Invalid operator signature")
    payload = parse_payload(request.headers.get("content-type", ""), body)
    outcome = await process_callback(session, operator, payload)
    return CallbackAck(status=outcome)


async def _alert(session: Any, intent_id: str, operator: str, kind: str, detail: str) -> None:
    await session.execute(
        text(
            "INSERT INTO reconciliation_alerts (intent_id, operator, kind, detail) "
            "VALUES (:i, :o, :k, :d)"
        ),
        {"i": intent_id, "o": operator, "k": kind, "d": detail},
    )


async def process_callback(session: Any, operator: str, payload: CallbackPayload) -> str:
    intent = (
        (
            await session.execute(
                text(
                    "SELECT id, merchant_id, status, operator, operator_ref, amount "
                    "FROM payment_intents WHERE id = :i FOR UPDATE"
                ),
                {"i": payload.reference},
            )
        )
        .mappings()
        .first()
    )
    if intent is None:
        await session.rollback()
        raise ApiError(404, "not_found", "Not found", "Unknown payment reference")

    # Déduplication : (operateur, référence opérateur) unique. Un doublon concurrent attend ici
    # que le premier soit validé, puis tombe dans le ON CONFLICT.
    inserted = (
        await session.execute(
            text(
                "INSERT INTO operator_callbacks (operator, operator_ref, intent_id, status, payload) "
                "VALUES (:o, :r, :i, :s, CAST(:p AS jsonb)) "
                "ON CONFLICT (operator, operator_ref) DO NOTHING RETURNING id"
            ),
            {
                "o": operator,
                "r": payload.operator_ref,
                "i": intent["id"],
                "s": payload.status,
                "p": payload.model_dump_json(),
            },
        )
    ).scalar_one_or_none()
    if inserted is None:
        await session.rollback()
        return "duplicate"

    status = Status(intent["status"])
    if intent["operator"] != operator:
        await _alert(
            session,
            intent["id"],
            operator,
            "operator_mismatch",
            f"callback from {operator}, intent routed to {intent['operator']}",
        )
        await session.commit()
        return "ignored"
    if status is Status.EXPIRED:  # XG-07 : enregistré, état inchangé, alerte de rapprochement
        await _alert(
            session,
            intent["id"],
            operator,
            "late_callback",
            f"callback '{payload.status}' received after expiration",
        )
        await session.commit()
        return "ignored"
    if status is not Status.PROCESSING:
        await _alert(
            session,
            intent["id"],
            operator,
            "unexpected_callback",
            f"callback '{payload.status}' while intent is {status.value}",
        )
        await session.commit()
        return "ignored"
    if payload.amount != intent["amount"]:
        await _alert(
            session,
            intent["id"],
            operator,
            "amount_mismatch",
            f"callback amount {payload.amount}, intent amount {intent['amount']}",
        )
        await session.commit()
        return "ignored"

    if payload.status == "success":
        await apply_event(session, intent, Event.CALLBACK_OK, "operator_callback_ok", operator)
        await session.execute(
            text(
                "UPDATE payment_intents SET succeeded_at = now(), "
                "operator_ref = COALESCE(operator_ref, :r) WHERE id = :i"
            ),
            {"r": payload.operator_ref, "i": intent["id"]},
        )
        entries = payment_succeeded_entries(operator, intent["merchant_id"], intent["amount"])
        await post_transaction(session, f"payment {intent['id']}", entries)
        event_type = "payment.succeeded"
    else:
        await apply_event(session, intent, Event.CALLBACK_KO, "operator_callback_ko", operator)
        event_type = "payment.failed"
    # Outbox : même transaction que le changement d'état et l'écriture au ledger.
    await emit_event(
        session,
        intent["merchant_id"],
        await _livemode(session, intent["id"]),
        event_type,
        await intent_snapshot(session, intent["id"]),
    )
    await session.commit()
    return "processed"


async def _livemode(session: Any, intent_id: str) -> bool:
    return bool(
        (
            await session.execute(
                text("SELECT livemode FROM payment_intents WHERE id = :i"), {"i": intent_id}
            )
        ).scalar_one()
    )
