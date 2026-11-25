"""Idempotence en base (lot 2).

Le verrou d'unicité PostgreSQL fait le travail : INSERT ... ON CONFLICT DO NOTHING bloque tant que
la transaction concurrente (même clé) n'est pas terminée. Une seule requête exécute l'effet ;
les autres rejouent la réponse enregistrée. La ligne de clé et l'effet métier sont dans la MÊME
transaction : pas de clé orpheline si l'effet échoue.
"""

import hashlib
import json
from collections.abc import Awaitable, Callable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.errors import ApiError

RETENTION = "24 hours"

Handler = Callable[[], Awaitable[tuple[int, str]]]


def request_hash(method: str, path: str, body: bytes) -> str:
    try:
        canonical = json.dumps(json.loads(body), sort_keys=True, separators=(",", ":")).encode()
    except ValueError:
        canonical = body
    return hashlib.sha256(method.encode() + b"|" + path.encode() + b"|" + canonical).hexdigest()


async def run_idempotent(
    session: AsyncSession,
    environment_id: str,
    key: str | None,
    req_hash: str,
    handler: Handler,
) -> tuple[int, str, bool]:
    """Retourne (status, body_json, replayed). Le commit est fait ici."""
    if key is None:
        try:
            status, body = await handler()
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
        return status, body, False

    await session.execute(
        text(
            "DELETE FROM idempotency_keys WHERE environment_id = :e AND key = :k "
            f"AND created_at < now() - interval '{RETENTION}'"
        ),
        {"e": environment_id, "k": key},
    )
    inserted = (
        await session.execute(
            text(
                "INSERT INTO idempotency_keys (environment_id, key, request_hash) "
                "VALUES (:e, :k, :h) ON CONFLICT (environment_id, key) DO NOTHING RETURNING id"
            ),
            {"e": environment_id, "k": key, "h": req_hash},
        )
    ).scalar_one_or_none()

    if inserted is not None:
        try:
            status, body = await handler()
            await session.execute(
                text(
                    "UPDATE idempotency_keys SET status_code = :s, response_body = :b WHERE id = :i"
                ),
                {"s": status, "b": body, "i": inserted},
            )
            await session.commit()
        except BaseException:
            await session.rollback()
            raise
        return status, body, False

    # Conflit : la requête concurrente a été validée (sinon notre INSERT aurait réussi).
    row = (
        (
            await session.execute(
                text(
                    "SELECT request_hash, status_code, response_body FROM idempotency_keys "
                    "WHERE environment_id = :e AND key = :k"
                ),
                {"e": environment_id, "k": key},
            )
        )
        .mappings()
        .first()
    )
    await session.rollback()
    if row is None or row["status_code"] is None:
        raise ApiError(
            409, "idempotency_in_progress", "Conflict", "A request with this key is in progress"
        )
    if row["request_hash"] != req_hash:
        raise ApiError(
            422,
            "idempotency_key_reused",
            "Unprocessable",
            "Idempotency-Key was already used with a different request",
        )
    return int(row["status_code"]), str(row["response_body"]), True
