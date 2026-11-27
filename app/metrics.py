"""Sondes et métriques Prometheus : /healthz, /readyz, /metrics."""

from typing import Annotated

from fastapi import APIRouter, Depends, Response
from prometheus_client import CONTENT_TYPE_LATEST, Gauge, generate_latest
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import Session
from app.db import get_session
from app.observability import REGISTRY
from app.operators_client.client import OperatorGateway, get_gateway

router = APIRouter(tags=["ops"])

INTENTS = Gauge(
    "xaalis_payment_intents",
    "Intents par statut et opérateur",
    ["status", "operator"],
    registry=REGISTRY,
)
BREAKER = Gauge(
    "xaalis_circuit_breaker_state",
    "État du disjoncteur (0=fermé, 1=semi-ouvert, 2=ouvert)",
    ["operator"],
    registry=REGISTRY,
)
WEBHOOK_QUEUE = Gauge(
    "xaalis_webhook_queue_depth", "Webhooks à envoyer (dus maintenant)", registry=REGISTRY
)
WEBHOOK_DEAD = Gauge("xaalis_webhook_dead_letters", "Webhooks en dead letter", registry=REGISTRY)
DISCREPANCIES = Gauge(
    "xaalis_reconciliation_discrepancies",
    "Écarts du dernier rapprochement",
    ["kind"],
    registry=REGISTRY,
)

_BREAKER_VALUE = {"closed": 0, "half_open": 1, "open": 2}


class Status(BaseModel):
    status: str


async def refresh_gauges(session: AsyncSession, gateway: OperatorGateway) -> None:
    INTENTS.clear()
    rows = await session.execute(
        text(
            "SELECT status, COALESCE(operator, 'none') AS op, count(*) AS n "
            "FROM payment_intents GROUP BY 1, 2"
        )
    )
    for r in rows.mappings():
        INTENTS.labels(r["status"], r["op"]).set(r["n"])
    for name, breaker in gateway.breakers.items():
        BREAKER.labels(name).set(_BREAKER_VALUE[breaker.state.value])
    WEBHOOK_QUEUE.set(
        (
            await session.execute(
                text(
                    "SELECT count(*) FROM webhook_deliveries "
                    "WHERE status = 'pending' AND next_attempt_at <= now()"
                )
            )
        ).scalar_one()
    )
    WEBHOOK_DEAD.set(
        (
            await session.execute(
                text("SELECT count(*) FROM webhook_deliveries WHERE status = 'dead'")
            )
        ).scalar_one()
    )
    DISCREPANCIES.clear()
    latest = (
        await session.execute(text("SELECT max(day) FROM reconciliation_discrepancies"))
    ).scalar_one()
    if latest is not None:
        kinds = await session.execute(
            text(
                "SELECT kind, count(*) AS n FROM reconciliation_discrepancies "
                "WHERE day = :d GROUP BY kind"
            ),
            {"d": latest},
        )
        for r in kinds.mappings():
            DISCREPANCIES.labels(r["kind"]).set(r["n"])


@router.get("/healthz", response_model=Status)
async def healthz() -> Status:
    return Status(status="ok")


@router.get("/readyz", response_model=Status, responses={503: {"model": Status}})
async def readyz(
    response: Response, session: Annotated[AsyncSession, Depends(get_session)]
) -> Status:
    try:
        await session.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001
        response.status_code = 503
        return Status(status="database unavailable")
    return Status(status="ready")


@router.get("/metrics", response_class=Response, responses={200: {"content": {"text/plain": {}}}})
async def metrics(
    session: Session, gateway: Annotated[OperatorGateway, Depends(get_gateway)]
) -> Response:
    await refresh_gauges(session, gateway)
    return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)
