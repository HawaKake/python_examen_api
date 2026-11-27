from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Query, Request, Response

from app.auth import AnyAuth, Limiter, SecretAuth, Session
from app.config import settings
from app.errors import ProblemDetails
from app.idempotency import request_hash, run_idempotent
from app.observability import current_request_id
from app.operators_client.client import OperatorGateway, get_gateway
from app.payments import service
from app.payments.schemas import PaymentIntentIn, PaymentIntentList, PaymentIntentOut
from app.ratelimit import enforce

router = APIRouter(tags=["payment-intents"])

PROBLEMS: dict[int | str, dict[str, Any]] = {
    401: {"model": ProblemDetails},
    404: {"model": ProblemDetails},
    409: {"model": ProblemDetails},
    422: {"model": ProblemDetails},
}
IdemKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=255)]


def _json(status: int, body: str, replayed: bool) -> Response:
    headers = {"Idempotent-Replayed": "true"} if replayed else {}
    return Response(
        content=body.encode(), status_code=status, media_type="application/json", headers=headers
    )


@router.post(
    "/v1/payment-intents", response_model=PaymentIntentOut, status_code=201, responses=PROBLEMS
)
async def create_payment_intent(
    body: PaymentIntentIn,
    request: Request,
    auth: SecretAuth,
    session: Session,
    limiter: Limiter,
    idempotency_key: IdemKey = None,
) -> Response:
    async def handler() -> tuple[int, str]:
        # XG-13 : 20 créations par minute par numéro de payeur (les rejeux idempotents ne comptent pas)
        await enforce(limiter, f"payer:{body.payer_phone}", settings.rate_limit_payer_intents)
        out = await service.create_intent(session, auth, body)
        return 201, out.model_dump_json()

    h = request_hash(request.method, request.url.path, await request.body())
    status, payload, replayed = await run_idempotent(
        session, auth.environment_id, idempotency_key, h, handler
    )
    return _json(status, payload, replayed)


@router.get("/v1/payment-intents/{intent_id}", response_model=PaymentIntentOut, responses=PROBLEMS)
async def get_payment_intent(intent_id: str, auth: AnyAuth, session: Session) -> PaymentIntentOut:
    return service.to_out(await service.get_intent_row(session, auth, intent_id))


@router.get("/v1/payment-intents", response_model=PaymentIntentList, responses=PROBLEMS)
async def list_payment_intents(
    auth: SecretAuth,
    session: Session,
    status: str | None = None,
    limit: Annotated[int, Query()] = 10,
    starting_after: str | None = None,
) -> PaymentIntentList:
    data, more = await service.list_intents(session, auth, status, limit, starting_after)
    return PaymentIntentList(data=data, has_more=more)


@router.post(
    "/v1/payment-intents/{intent_id}/cancel", response_model=PaymentIntentOut, responses=PROBLEMS
)
async def cancel_payment_intent(
    intent_id: str, auth: SecretAuth, session: Session
) -> PaymentIntentOut:
    out = await service.cancel_intent(session, auth, intent_id)
    await session.commit()
    return out


@router.post(
    "/v1/payment-intents/{intent_id}/confirm",
    response_model=PaymentIntentOut,
    status_code=202,
    responses=PROBLEMS,
)
async def confirm_payment_intent(
    intent_id: str,
    request: Request,
    auth: SecretAuth,
    session: Session,
    gateway: Annotated[OperatorGateway, Depends(get_gateway)],
    idempotency_key: IdemKey = None,
) -> Response:
    request_id = current_request_id()

    async def handler() -> tuple[int, str]:
        out = await service.confirm_intent(session, auth, intent_id, gateway, request_id)
        return 202, out.model_dump_json()

    h = request_hash(request.method, request.url.path, await request.body())
    status, payload, replayed = await run_idempotent(
        session, auth.environment_id, idempotency_key, h, handler
    )
    return _json(status, payload, replayed)
