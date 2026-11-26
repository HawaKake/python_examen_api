from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.db import get_session
from app.main import app

TABLES = (
    "ledger_entries, ledger_transactions, operator_callbacks, reconciliation_alerts, payment_events, payment_intents, "
    "idempotency_keys, api_keys, merchant_environments, merchants"
)


@pytest.fixture
async def session() -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    await engine.dispose()


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def override() -> AsyncIterator[AsyncSession]:
        async with factory() as s:
            yield s

    app.dependency_overrides[get_session] = override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()
    await engine.dispose()


async def admin_headers(client: httpx.AsyncClient) -> dict[str, str]:
    r = await client.post(
        "/v1/admin/token",
        json={"email": settings.admin_email, "password": settings.admin_password},
    )
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def make_merchant(client: httpx.AsyncClient, name: str = "Boutique") -> dict[str, Any]:
    h = await admin_headers(client)
    r = await client.post(
        "/v1/admin/merchants", headers=h, json={"name": name, "email": f"{name}@ex.sn"}
    )
    assert r.status_code == 201, r.text
    data: dict[str, Any] = r.json()
    return data


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}
