from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request, Response

from app.auth import AnyAuth, SecretAuth, Session
from app.errors import ProblemDetails
from app.idempotency import request_hash, run_idempotent
from app.payments import service
from app.payments.schemas import PaymentIntentIn, PaymentIntentList, PaymentIntentOut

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
    idempotency_key: IdemKey = None,
) -> Response:
    async def handler() -> tuple[int, str]:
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
