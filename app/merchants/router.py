import hmac
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Response
from pydantic import BaseModel, ConfigDict, Field

from app.auth import AdminAuth, SecretAuth, Session
from app.config import settings
from app.errors import ApiError, ProblemDetails
from app.merchants import service
from app.security import create_admin_token

router = APIRouter()


class AdminTokenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class AdminTokenOut(BaseModel):
    access_token: str
    token_type: str = "Bearer"


class MerchantIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, Field(min_length=1, max_length=120)]
    email: Annotated[
        str, Field(min_length=3, max_length=200, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    ]


class MerchantCreated(BaseModel):
    id: str
    object: str = "merchant"
    name: str
    email: str
    # Clés test (affichées une seule fois)
    public_key: str
    secret_key: str
    signing_secret: str
    # Clés live (affichées une seule fois, champs additionnels)
    live_public_key: str
    live_secret_key: str
    live_signing_secret: str


class MerchantOut(BaseModel):
    id: str
    object: str = "merchant"
    name: str
    email: str
    created_at: datetime


class MerchantList(BaseModel):
    object: str = "list"
    data: list[MerchantOut]


class RotatedKey(BaseModel):
    object: str = "api_key"
    livemode: bool
    public_key: str
    secret_key: str
    previous_keys_valid_for_hours: int = 24


@router.post("/v1/admin/token", response_model=AdminTokenOut, tags=["admin"])
async def admin_token(body: AdminTokenIn) -> AdminTokenOut:
    ok_email = hmac.compare_digest(body.email.encode(), settings.admin_email.encode())
    ok_pwd = hmac.compare_digest(body.password.encode(), settings.admin_password.encode())
    if not (ok_email and ok_pwd):
        raise ApiError(401, "unauthorized", "Unauthorized", "Invalid admin credentials")
    return AdminTokenOut(access_token=create_admin_token(body.email))


@router.post(
    "/v1/admin/merchants",
    response_model=MerchantCreated,
    status_code=201,
    tags=["admin"],
    responses={409: {"model": ProblemDetails}, 401: {"model": ProblemDetails}},
)
async def create_merchant(body: MerchantIn, _: AdminAuth, session: Session) -> MerchantCreated:
    merchant_id, test, live = await service.create_merchant(session, body.name, body.email)
    return MerchantCreated(
        id=merchant_id,
        name=body.name,
        email=body.email,
        public_key=test.public_key,
        secret_key=test.secret_key,
        signing_secret=test.signing_secret,
        live_public_key=live.public_key,
        live_secret_key=live.secret_key,
        live_signing_secret=live.signing_secret,
    )


@router.get("/v1/admin/merchants", response_model=MerchantList, tags=["admin"])
async def list_merchants(_: AdminAuth, session: Session) -> MerchantList:
    rows = await service.list_merchants(session)
    return MerchantList(data=[MerchantOut(**r) for r in rows])


@router.post("/v1/api-keys/rotate", response_model=RotatedKey, status_code=201, tags=["keys"])
async def rotate(auth: SecretAuth, session: Session, response: Response) -> RotatedKey:
    sk, pk = await service.rotate_secret_key(session, auth.environment_id, auth.livemode)
    response.headers["Cache-Control"] = "no-store"
    return RotatedKey(livemode=auth.livemode, public_key=pk, secret_key=sk)
