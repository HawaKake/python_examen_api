from datetime import date, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header, Request, Response
from pydantic import BaseModel, ConfigDict

from app.auth import AdminAuth, SecretAuth, Session, SignedAuth
from app.errors import ProblemDetails
from app.idempotency import request_hash, run_idempotent
from app.payouts import service

router = APIRouter()
PROBLEMS: dict[int | str, dict[str, Any]] = {
    401: {"model": ProblemDetails},
    409: {"model": ProblemDetails},
}
IdemKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=255)]


class PayoutResponse(BaseModel):
    id: str
    object: str
    amount: int
    currency: str
    status: str
    livemode: bool
    created_at: datetime


class SettlementIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: date  # règle tous les paiements réussis AVANT ce jour (heure de Dakar)


class SettlementOut(BaseModel):
    settled_intents: int
    amount_moved: int


@router.get(
    "/v1/balance",
    response_model=service.Balance,
    tags=["balance"],
    responses={401: {"model": ProblemDetails}},
)
async def balance(auth: SecretAuth, session: Session) -> service.Balance:
    return await service.get_balance(session, auth)


@router.post(
    "/v1/payouts",
    response_model=PayoutResponse,
    status_code=201,
    tags=["payouts"],
    responses=PROBLEMS,
)
async def create_payout(
    request: Request,
    auth: SecretAuth,
    _sig: SignedAuth,
    session: Session,
    idempotency_key: IdemKey = None,
) -> Response:
    async def handler() -> tuple[int, str]:
        out = await service.create_payout(session, auth)
        return 201, out.model_dump_json()

    h = request_hash(request.method, request.url.path, await request.body())
    status, payload, replayed = await run_idempotent(
        session, auth.environment_id, idempotency_key, h, handler
    )
    headers = {"Idempotent-Replayed": "true"} if replayed else {}
    return Response(
        content=payload.encode(), status_code=status, media_type="application/json", headers=headers
    )


@router.post(
    "/v1/admin/settlements",
    response_model=SettlementOut,
    tags=["admin"],
    responses={401: {"model": ProblemDetails}},
)
async def run_settlement(body: SettlementIn, _: AdminAuth, session: Session) -> SettlementOut:
    return SettlementOut(**await service.run_settlement(session, body.date))
