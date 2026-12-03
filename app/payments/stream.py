"""SSE : pousse chaque changement d'état d'un intent (page de paiement côté client)."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.auth import AuthContext, _auth_from_key, _bearer
from app.config import settings
from app.db import get_session_factory
from app.domain.state_machine import TERMINAL, Status
from app.errors import ProblemDetails
from app.payments.service import get_intent_row, to_out

router = APIRouter(tags=["payment-intents"])
MAX_STREAM_SECONDS = 20 * 60  # un intent vit 15 min : on ferme toujours après 20 min
# Le flux sert la page de paiement : il se ferme dès que l'issue du paiement est connue
# (succeeded inclus). Les remboursements ultérieurs se lisent via GET ou les webhooks.
STREAM_END = TERMINAL | {Status.SUCCEEDED}


def sse(event: str, data: object, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


async def _events_after(
    factory: async_sessionmaker[AsyncSession], intent_id: str, after: int
) -> list[dict[str, object]]:
    async with factory() as session:  # connexion rendue entre deux sondages
        rows = await session.execute(
            text(
                "SELECT id, old_state, new_state, cause, created_at FROM payment_events "
                "WHERE intent_id = :i AND id > :a ORDER BY id"
            ),
            {"i": intent_id, "a": after},
        )
        return [dict(r) for r in rows.mappings()]


async def stream_intent(
    factory: async_sessionmaker[AsyncSession],
    auth: AuthContext,
    intent_id: str,
    last_id: int,
    request: Request,
) -> AsyncIterator[str]:
    async with factory() as session:
        intent = to_out(await get_intent_row(session, auth, intent_id))
        cursor = (
            await session.execute(
                text("SELECT COALESCE(max(id), 0) FROM payment_events WHERE intent_id = :i"),
                {"i": intent_id},
            )
        ).scalar_one()
    yield sse("snapshot", intent.model_dump(mode="json"), int(cursor))
    if Status(intent.status) in STREAM_END:
        return
    cursor = max(int(cursor), last_id) if last_id else int(cursor)
    waited = last_ping = 0.0
    while waited < MAX_STREAM_SECONDS:
        if await request.is_disconnected():
            return
        await asyncio.sleep(settings.sse_poll_seconds)
        waited += settings.sse_poll_seconds
        for ev in await _events_after(factory, intent_id, cursor):
            cursor = int(str(ev["id"]))
            yield sse(
                "status_changed",
                {
                    "id": intent_id,
                    "old_status": ev["old_state"],
                    "status": ev["new_state"],
                    "cause": ev["cause"],
                    "occurred_at": ev["created_at"],
                },
                cursor,
            )
            if Status(str(ev["new_state"])) in STREAM_END:
                return
        if waited - last_ping >= 15:  # commentaire SSE : garde la connexion ouverte (proxies)
            last_ping = waited
            yield ": keep-alive\n\n"


@router.get(
    "/v1/payment-intents/{intent_id}/stream",
    response_class=StreamingResponse,
    responses={
        200: {"content": {"text/event-stream": {}}},
        401: {"model": ProblemDetails},
        404: {"model": ProblemDetails},
    },
)
async def stream(
    intent_id: str,
    request: Request,
    factory: Annotated[async_sessionmaker[AsyncSession], Depends(get_session_factory)],
) -> StreamingResponse:
    token = _bearer(request)
    async with factory() as session:  # authentification, puis la connexion est relâchée
        auth = await _auth_from_key(session, token, allow_public=True)
        await get_intent_row(session, auth, intent_id)  # 404 avant d'ouvrir le flux
    last = request.headers.get("last-event-id", "")
    return StreamingResponse(
        stream_intent(factory, auth, intent_id, int(last) if last.isdigit() else 0, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
