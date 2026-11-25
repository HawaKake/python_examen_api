from dataclasses import dataclass
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ApiError
from app.ids import new_id
from app.security import (
    generate_public_key,
    generate_secret_key,
    generate_signing_secret,
    hash_key,
)


@dataclass(frozen=True)
class EnvKeys:
    public_key: str
    secret_key: str
    signing_secret: str


async def _create_environment(session: AsyncSession, merchant_id: str, livemode: bool) -> EnvKeys:
    env_id = new_id("env")
    pk, sk, sig = (
        generate_public_key(livemode),
        generate_secret_key(livemode),
        generate_signing_secret(),
    )
    await session.execute(
        text(
            "INSERT INTO merchant_environments (id, merchant_id, livemode, public_key, "
            "signing_secret) VALUES (:i, :m, :l, :p, :s)"
        ),
        {"i": env_id, "m": merchant_id, "l": livemode, "p": pk, "s": sig},
    )
    await session.execute(
        text("INSERT INTO api_keys (id, environment_id, secret_hash) VALUES (:i, :e, :h)"),
        {"i": new_id("key"), "e": env_id, "h": hash_key(sk)},
    )
    return EnvKeys(pk, sk, sig)


async def create_merchant(
    session: AsyncSession, name: str, email: str
) -> tuple[str, EnvKeys, EnvKeys]:
    merchant_id = new_id("m")
    try:
        await session.execute(
            text("INSERT INTO merchants (id, name, email) VALUES (:i, :n, :e)"),
            {"i": merchant_id, "n": name, "e": email},
        )
    except IntegrityError:
        await session.rollback()
        raise ApiError(
            409, "merchant_exists", "Conflict", "A merchant with this email exists"
        ) from None
    test_keys = await _create_environment(session, merchant_id, livemode=False)
    live_keys = await _create_environment(session, merchant_id, livemode=True)
    await session.commit()
    return merchant_id, test_keys, live_keys


async def list_merchants(session: AsyncSession) -> list[dict[str, Any]]:
    rows = await session.execute(
        text("SELECT id, name, email, created_at FROM merchants ORDER BY id DESC LIMIT 100")
    )
    return [dict(r) for r in rows.mappings()]


async def rotate_secret_key(
    session: AsyncSession, environment_id: str, livemode: bool
) -> tuple[str, str]:
    """Nouvelle clé secrète ; les anciennes restent valides 24 h puis expirent."""
    await session.execute(
        text("SELECT id FROM merchant_environments WHERE id = :e FOR UPDATE"),
        {"e": environment_id},
    )
    sk = generate_secret_key(livemode)
    await session.execute(
        text(
            "UPDATE api_keys SET expires_at = now() + interval '24 hours' "
            "WHERE environment_id = :e AND expires_at IS NULL"
        ),
        {"e": environment_id},
    )
    await session.execute(
        text("INSERT INTO api_keys (id, environment_id, secret_hash) VALUES (:i, :e, :h)"),
        {"i": new_id("key"), "e": environment_id, "h": hash_key(sk)},
    )
    public_key = (
        await session.execute(
            text("SELECT public_key FROM merchant_environments WHERE id = :e"),
            {"e": environment_id},
        )
    ).scalar_one()
    await session.commit()
    return sk, str(public_key)
