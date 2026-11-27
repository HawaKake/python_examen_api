"""Envoi des webhooks : signature, backoff exponentiel + jitter, dead letter."""

import hashlib
import hmac
import json
import random
import time
from collections.abc import Callable

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.webhooks.ssrf import validate_webhook_url

MAX_ATTEMPTS = 8
BASE_DELAY = 80.0  # s ; délais 80, 240, 720, 2160, 6480, 19440, 58320 -> total ~24,3 h
FACTOR = 3.0
JITTER = 0.2


def retry_delay(attempt: int, rng: random.Random | None = None) -> float:
    """Délai avant la tentative suivante, après l'échec n°`attempt` (1..7), avec jitter ±20 %."""
    r = rng or random.Random()  # noqa: S311
    base = BASE_DELAY * FACTOR ** (attempt - 1)
    return base * (1 + r.uniform(-JITTER, JITTER))


def sign_payload(secret: str, timestamp: int, body: bytes) -> str:
    return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def signature_header(secret: str, timestamp: int, body: bytes) -> str:
    return f"t={timestamp},v1={sign_payload(secret, timestamp, body)}"


def build_body(payload: dict[str, object]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()


async def deliver_one(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    rng: random.Random | None = None,
    now_fn: Callable[[], float] = time.time,
) -> bool:
    """Prend UNE livraison due (SKIP LOCKED : plusieurs workers sans doublon) et l'envoie."""
    async with factory() as session:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT d.id, d.event_id, d.attempts, e.payload, e.type, e.request_id, "
                        "w.url, w.secret, w.livemode "
                        "FROM webhook_deliveries d "
                        "JOIN outbox_events e ON e.id = d.event_id "
                        "JOIN webhook_endpoints w ON w.id = d.endpoint_id "
                        "WHERE d.status = 'pending' AND d.next_attempt_at <= now() "
                        "ORDER BY d.next_attempt_at LIMIT 1 FOR UPDATE OF d SKIP LOCKED"
                    )
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            return False
        body = build_body(row["payload"])
        ts = int(now_fn())
        error: str | None = None
        code: int | None = None
        try:
            await validate_webhook_url(row["url"], row["livemode"])  # anti DNS-rebinding
            resp = await http.post(
                row["url"],
                content=body,
                headers={
                    "Content-Type": "application/json",
                    "X-Xaalis-Signature": signature_header(row["secret"], ts, body),
                    "X-Xaalis-Event-Id": row["event_id"],
                    **({"X-Request-Id": row["request_id"]} if row["request_id"] else {}),
                },
            )
            code = resp.status_code
            if not 200 <= code < 300:
                error = f"HTTP {code}"
        except Exception as exc:  # noqa: BLE001
            error = getattr(exc, "detail", None) or f"{type(exc).__name__}: {exc}"
        attempts = row["attempts"] + 1
        if error is None:
            await session.execute(
                text(
                    "UPDATE webhook_deliveries SET status='delivered', attempts=:a, "
                    "delivered_at=now(), last_error=NULL, last_status_code=:c WHERE id=:i"
                ),
                {"a": attempts, "c": code, "i": row["id"]},
            )
        elif attempts >= MAX_ATTEMPTS:
            await session.execute(
                text(
                    "UPDATE webhook_deliveries SET status='dead', attempts=:a, "
                    "last_error=:e, last_status_code=:c WHERE id=:i"
                ),
                {"a": attempts, "e": error, "c": code, "i": row["id"]},
            )
        else:
            await session.execute(
                text(
                    "UPDATE webhook_deliveries SET attempts=:a, last_error=:e, last_status_code=:c, "
                    "next_attempt_at = now() + make_interval(secs => :s) WHERE id=:i"
                ),
                {
                    "a": attempts,
                    "e": error,
                    "c": code,
                    "s": retry_delay(attempts, rng),
                    "i": row["id"],
                },
            )
        await session.commit()
        return True


async def deliver_due(
    factory: async_sessionmaker[AsyncSession],
    http: httpx.AsyncClient,
    limit: int = 100,
    rng: random.Random | None = None,
) -> int:
    done = 0
    while done < limit and await deliver_one(factory, http, rng):
        done += 1
    return done
