from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header, Request, Response
from pydantic import BaseModel

from app.auth import SecretAuth, Session, SignedAuth
from app.errors import ProblemDetails
from app.idempotency import request_hash, run_idempotent
from app.refunds.service import RefundIn, create_refund

router = APIRouter(tags=["refunds"])
PROBLEMS: dict[int | str, dict[str, Any]] = {
    401: {"model": ProblemDetails},
    404: {"model": ProblemDetails},
    409: {"model": ProblemDetails},
    422: {"model": ProblemDetails},
}
IdemKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=255)]


class RefundResponse(BaseModel):
    id: str
    object: str
    payment_intent: str
    amount: int
    status: str
    livemode: bool
    created_at: datetime


@router.post("/v1/refunds", response_model=RefundResponse, status_code=201, responses=PROBLEMS)
async def post_refund(
    body: RefundIn,
    request: Request,
    auth: SecretAuth,
    _sig: SignedAuth,
    session: Session,
    idempotency_key: IdemKey = None,
) -> Response:
    async def handler() -> tuple[int, str]:
        out = await create_refund(session, auth, body)
        return 201, out.model_dump_json()

    h = request_hash(request.method, request.url.path, await request.body())
    status, payload, replayed = await run_idempotent(
        session, auth.environment_id, idempotency_key, h, handler
    )
    headers = {"Idempotent-Replayed": "true"} if replayed else {}
    return Response(
        content=payload.encode(), status_code=status, media_type="application/json", headers=headers
    )
