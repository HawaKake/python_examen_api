import asyncio
import hashlib
import hmac
import json
import time

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

import merchant_demo.main as demo
from app.config import settings
from app.seed import seed_demo
from tests.conftest import bearer


async def test_seed_is_idempotent_and_demo_key_works(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    assert await seed_demo(session) is True
    assert await seed_demo(session) is False
    r = await client.get("/v1/payment-intents", headers=bearer(settings.demo_secret_key))
    assert r.status_code == 200


async def test_merchant_demo_verifies_signature() -> None:
    demo.received.clear()
    body = json.dumps({"id": "evt_1", "type": "payment.succeeded"}).encode()
    ts = int(time.time())
    sig = hmac.new(
        settings.demo_webhook_secret.encode(), f"{ts}.".encode() + body, hashlib.sha256
    ).hexdigest()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=demo.app), base_url="http://d"
    ) as c:
        ok = await c.post(
            "/webhooks", content=body, headers={"X-Xaalis-Signature": f"t={ts},v1={sig}"}
        )
        assert ok.json() == {"status": "received"}
        dup = await c.post(
            "/webhooks", content=body, headers={"X-Xaalis-Signature": f"t={ts},v1={sig}"}
        )
        assert dup.json() == {"status": "duplicate"}
        bad = await c.post(
            "/webhooks", content=body, headers={"X-Xaalis-Signature": f"t={ts},v1=00"}
        )
        assert bad.status_code == 400
        old = ts - 400
        sig_old = hmac.new(
            settings.demo_webhook_secret.encode(), f"{old}.".encode() + body, hashlib.sha256
        ).hexdigest()
        r = await c.post(
            "/webhooks", content=body, headers={"X-Xaalis-Signature": f"t={old},v1={sig_old}"}
        )
        assert r.status_code == 400


async def test_concurrent_seeding_creates_one_merchant(session: AsyncSession) -> None:
    """Plusieurs processus API qui démarrent ensemble (WEB_CONCURRENCY > 1) : un seul crée."""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def run() -> bool:
        async with factory() as s:
            return await seed_demo(s)

    results = await asyncio.gather(*[run() for _ in range(6)])
    assert results.count(True) == 1 and results.count(False) == 5
    n = (await session.execute(text("SELECT count(*) FROM merchants"))).scalar_one()
    assert n == 1
    await engine.dispose()
