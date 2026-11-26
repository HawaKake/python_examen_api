import secrets
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.auth import SecretAuth, Session
from app.errors import ProblemDetails, not_found
from app.events import ALLOWED_EVENTS, fan_out
from app.ids import new_id
from app.webhooks.ssrf import validate_webhook_url

router = APIRouter(tags=["webhooks"])
PROBLEMS: dict[int | str, dict[str, Any]] = {
    401: {"model": ProblemDetails},
    404: {"model": ProblemDetails},
    422: {"model": ProblemDetails},
}


class EndpointIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: Annotated[str, Field(min_length=8, max_length=2048, pattern=r"^https?://")]
    events: Annotated[list[str], Field(min_length=1, max_length=20)] = ["*"]  # noqa: RUF012


class EndpointOut(BaseModel):
    id: str
    object: str = "webhook_endpoint"
    livemode: bool
    url: str
    events: list[str]
    secret: str  # affiché une seule fois
    created_at: datetime


class DeliveryOut(BaseModel):
    endpoint_id: str
    status: str
    attempts: int
    last_error: str | None
    last_status_code: int | None


class EventOut(BaseModel):
    id: str
    object: str = "event"
    type: str
    livemode: bool
    created_at: datetime
    deliveries: list[DeliveryOut]


class ReplayOut(BaseModel):
    id: str
    status: str = "queued"
    deliveries: int


@router.post(
    "/v1/webhook-endpoints", response_model=EndpointOut, status_code=201, responses=PROBLEMS
)
async def create_endpoint(body: EndpointIn, auth: SecretAuth, session: Session) -> EndpointOut:
    from app.errors import ApiError

    unknown = [e for e in body.events if e != "*" and e not in ALLOWED_EVENTS]
    if unknown:
        raise ApiError(
            422, "invalid_event_type", "Unprocessable", f"Unknown event types: {', '.join(unknown)}"
        )
    await validate_webhook_url(body.url, auth.livemode)  # API7 SSRF
    endpoint_id = new_id("we")
    secret = f"whsec_{secrets.token_urlsafe(32)}"
    row = (
        (
            await session.execute(
                text(
                    "INSERT INTO webhook_endpoints (id, merchant_id, livemode, url, secret, events) "
                    "VALUES (:i, :m, :l, :u, :s, CAST(:e AS text[])) RETURNING created_at"
                ),
                {
                    "i": endpoint_id,
                    "m": auth.merchant_id,
                    "l": auth.livemode,
                    "u": body.url,
                    "s": secret,
                    "e": body.events,
                },
            )
        )
        .mappings()
        .one()
    )
    await session.commit()
    return EndpointOut(
        id=endpoint_id,
        livemode=auth.livemode,
        url=body.url,
        events=body.events,
        secret=secret,
        created_at=row["created_at"],
    )


async def _event_row(session: Session, auth: SecretAuth, event_id: str) -> Any:
    row = (
        (
            await session.execute(
                text(
                    "SELECT id, type, livemode, created_at FROM outbox_events "
                    "WHERE id = :i AND merchant_id = :m AND livemode = :l"
                ),
                {"i": event_id, "m": auth.merchant_id, "l": auth.livemode},
            )
        )
        .mappings()
        .first()
    )
    if row is None:
        raise not_found("event")
    return row


@router.get("/v1/webhook-events/{event_id}", response_model=EventOut, responses=PROBLEMS)
async def get_event(event_id: str, auth: SecretAuth, session: Session) -> EventOut:
    row = await _event_row(session, auth, event_id)
    ds = (
        (
            await session.execute(
                text(
                    "SELECT endpoint_id, status, attempts, last_error, last_status_code "
                    "FROM webhook_deliveries WHERE event_id = :e ORDER BY id"
                ),
                {"e": event_id},
            )
        )
        .mappings()
        .all()
    )
    return EventOut(
        id=row["id"],
        type=row["type"],
        livemode=row["livemode"],
        created_at=row["created_at"],
        deliveries=[DeliveryOut(**d) for d in ds],
    )


@router.post(
    "/v1/webhook-events/{event_id}/replay",
    response_model=ReplayOut,
    status_code=202,
    responses=PROBLEMS,
)
async def replay_event(event_id: str, auth: SecretAuth, session: Session) -> ReplayOut:
    """Renvoie un événement, même depuis la dead letter."""
    row = await _event_row(session, auth, event_id)
    await fan_out(session, event_id, auth.merchant_id, auth.livemode, row["type"])
    n = (
        await session.execute(
            text(
                "UPDATE webhook_deliveries SET status='pending', attempts=0, "
                "next_attempt_at=now(), last_error=NULL, last_status_code=NULL "
                "WHERE event_id = :e RETURNING id"
            ),
            {"e": event_id},
        )
    ).all()
    await session.commit()
    return ReplayOut(id=event_id, deliveries=len(n))
