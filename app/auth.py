"""Dépendances d'authentification : clé sk_/pk_ (marchand), JWT (admin), signature HMAC."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_session
from app.errors import ApiError
from app.ratelimit import RateLimiter, enforce, get_rate_limiter
from app.security import decode_admin_token, hash_key, verify_signature

Session = Annotated[AsyncSession, Depends(get_session)]


@dataclass(frozen=True)
class AuthContext:
    merchant_id: str
    environment_id: str
    livemode: bool
    key_kind: str  # "secret" | "public"
    key_id: str = ""


def _unauthorized(detail: str) -> ApiError:
    return ApiError(401, "unauthorized", "Unauthorized", detail, {"WWW-Authenticate": "Bearer"})


def _bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise _unauthorized("Missing or malformed Authorization header")
    return token.strip()


async def _auth_from_key(session: AsyncSession, token: str, allow_public: bool) -> AuthContext:
    if token.startswith("sk_"):
        row = (
            (
                await session.execute(
                    text(
                        "SELECT e.merchant_id, e.id AS env_id, e.livemode, k.id AS key_id "
                        "FROM api_keys k JOIN merchant_environments e ON e.id = k.environment_id "
                        "WHERE k.secret_hash = :h AND (k.expires_at IS NULL OR k.expires_at > now())"
                    ),
                    {"h": hash_key(token)},
                )
            )
            .mappings()
            .first()
        )
        kind = "secret"
    elif token.startswith("pk_") and allow_public:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT merchant_id, id AS env_id, livemode, id AS key_id "
                        "FROM merchant_environments WHERE public_key = :k"
                    ),
                    {"k": token},
                )
            )
            .mappings()
            .first()
        )
        kind = "public"
    else:
        raise _unauthorized("Invalid API key")
    if row is None:
        raise _unauthorized("Invalid API key")
    return AuthContext(row["merchant_id"], row["env_id"], row["livemode"], kind, row["key_id"])


Limiter = Annotated[RateLimiter, Depends(get_rate_limiter)]


async def require_secret_key(request: Request, session: Session, limiter: Limiter) -> AuthContext:
    ctx = await _auth_from_key(session, _bearer(request), allow_public=False)
    await enforce(limiter, f"key:{ctx.key_id}", settings.rate_limit_per_key)  # XG-13
    return ctx


async def require_any_key(request: Request, session: Session, limiter: Limiter) -> AuthContext:
    ctx = await _auth_from_key(session, _bearer(request), allow_public=True)
    await enforce(limiter, f"key:{ctx.key_id}", settings.rate_limit_per_key)  # XG-13
    return ctx


async def require_admin(request: Request) -> str:
    claims = decode_admin_token(_bearer(request))
    if claims is None:
        raise _unauthorized("Invalid or expired admin token")
    return str(claims["sub"])


SecretAuth = Annotated[AuthContext, Depends(require_secret_key)]
AnyAuth = Annotated[AuthContext, Depends(require_any_key)]
AdminAuth = Annotated[str, Depends(require_admin)]


async def require_signed_request(request: Request, auth: SecretAuth, session: Session) -> None:
    """Endpoints sensibles (remboursement, règlement) : signature HMAC en plus du Bearer."""
    ts = request.headers.get("x-xaalis-timestamp")
    sig = request.headers.get("x-xaalis-signature")
    if not ts or not sig:
        raise ApiError(401, "signature_missing", "Unauthorized", "Missing signature headers")
    secret = (
        await session.execute(
            text("SELECT signing_secret FROM merchant_environments WHERE id = :e"),
            {"e": auth.environment_id},
        )
    ).scalar_one()
    if not verify_signature(secret, ts, sig, await request.body()):
        raise ApiError(401, "signature_invalid", "Unauthorized", "Invalid request signature")


SignedAuth = Annotated[None, Depends(require_signed_request)]
