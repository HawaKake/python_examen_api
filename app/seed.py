"""Jeu de données de démo (SEED_DEMO=1) : un marchand avec clés connues et un webhook vers
merchant-demo. Valeurs factices, uniquement pour `docker compose up`."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.ids import new_id
from app.security import hash_key

DEMO_EMAIL = "demo@xaalis.sn"


async def seed_demo(session: AsyncSession) -> bool:
    """Idempotent. Retourne True si le marchand de démo a été créé."""
    merchant_id = new_id("m")
    env_id = new_id("env")
    # ON CONFLICT : si plusieurs processus API démarrent en même temps (WEB_CONCURRENCY > 1), un
    # seul crée le marchand ; les autres attendent la fin de sa transaction puis ne font rien.
    created = (
        await session.execute(
            text(
                "INSERT INTO merchants (id, name, email) VALUES (:i, 'Demo Shop', :e) "
                "ON CONFLICT (email) DO NOTHING RETURNING id"
            ),
            {"i": merchant_id, "e": DEMO_EMAIL},
        )
    ).first()
    if created is None:
        await session.rollback()
        return False
    await session.execute(
        text(
            "INSERT INTO merchant_environments (id, merchant_id, livemode, public_key, "
            "signing_secret) VALUES (:i, :m, false, :p, :s)"
        ),
        {
            "i": env_id,
            "m": merchant_id,
            "p": settings.demo_public_key,
            "s": settings.demo_signing_secret,
        },
    )
    await session.execute(
        text("INSERT INTO api_keys (id, environment_id, secret_hash) VALUES (:i, :e, :h)"),
        {"i": new_id("key"), "e": env_id, "h": hash_key(settings.demo_secret_key)},
    )
    await session.execute(
        text(
            "INSERT INTO webhook_endpoints (id, merchant_id, livemode, url, secret, events) "
            "VALUES (:i, :m, false, :u, :s, ARRAY['*'])"
        ),
        {
            "i": new_id("we"),
            "m": merchant_id,
            "u": settings.demo_webhook_url,
            "s": settings.demo_webhook_secret,
        },
    )
    await session.commit()
    return True
