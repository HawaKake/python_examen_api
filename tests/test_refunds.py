import asyncio

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import admin_headers, bearer, make_merchant
from tests.support import Sim, get_status, new_intent, paid_intent, post_refund


async def _bal(session: AsyncSession, account: str) -> int:
    r = await session.execute(
        text("SELECT COALESCE(SUM(amount),0) FROM ledger_entries WHERE account = :a"),
        {"a": account},
    )
    return int(r.scalar_one())


async def test_xg08_refund_requires_succeeded(env: Sim, client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"])
    r = await post_refund(client, m, pid)
    assert r.status_code == 409 and r.json()["code"] == "invalid_transition"


async def test_xg08_refund_window_30_days(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    m = await make_merchant(client)
    await paid_intent(env, client, m)
    pid = await paid_intent(env, client, m)
    await session.execute(
        text("UPDATE payment_intents SET succeeded_at = now() - interval '31 days' WHERE id = :i"),
        {"i": pid},
    )
    await session.commit()
    r = await post_refund(client, m, pid, 1000)
    assert r.status_code == 409 and r.json()["code"] == "refund_window_expired"


async def test_refund_partial_then_full_statuses_and_ledger_xg10(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    m = await make_merchant(client)
    await paid_intent(env, client, m)  # solde suffisant
    pid = await paid_intent(env, client, m)
    assert await _bal(session, f"test:merchant_pending:{m['id']}") == -19_640
    r1 = await post_refund(client, m, pid, 4_000)
    assert r1.status_code == 201 and r1.json()["id"].startswith("re_")
    d = await get_status(client, m["secret_key"], pid)
    assert d["status"] == "partially_refunded" and d["amount_refunded"] == 4_000
    r2 = await post_refund(client, m, pid)  # le reste : 6 000
    assert r2.status_code == 201 and r2.json()["amount"] == 6_000
    d = await get_status(client, m["secret_key"], pid)
    assert d["status"] == "refunded" and d["amount_refunded"] == 10_000
    # XG-10 : la commission n'est pas remboursée -> le marchand supporte les 180 FCFA
    assert await _bal(session, f"test:merchant_pending:{m['id']}") == -9_640
    assert await _bal(session, "test:xaalis_revenue") == -360
    h = await client.get("/v1/admin/ledger/health", headers=await admin_headers(client))
    assert h.json()["balanced"] is True
    r3 = await post_refund(client, m, pid, 1)
    assert r3.status_code == 409 and r3.json()["code"] == "invalid_transition"


async def test_xg09_cannot_exceed_initial_amount(env: Sim, client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    await paid_intent(env, client, m)
    pid = await paid_intent(env, client, m)
    await post_refund(client, m, pid, 7_000)
    r = await post_refund(client, m, pid, 3_001)
    assert r.status_code == 409 and r.json()["code"] == "refund_exceeds_amount"


async def test_xg11_insufficient_balance(env: Sim, client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    pid = await paid_intent(env, client, m)  # solde marchand = 9 820
    r = await post_refund(client, m, pid, 10_000)
    assert r.status_code == 409 and r.json()["code"] == "insufficient_balance"
    assert (await post_refund(client, m, pid, 9_820)).status_code == 201


async def test_xg09_50_concurrent_refunds_only_10_accepted(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    """50 remboursements simultanés de 1 000 sur un paiement de 10 000 : exactement 10 passent."""
    m = await make_merchant(client)
    await paid_intent(env, client, m)  # solde suffisant : seule XG-09 doit limiter
    pid = await paid_intent(env, client, m)
    results = await asyncio.gather(*[post_refund(client, m, pid, 1_000) for _ in range(50)])
    codes = [r.status_code for r in results]
    assert codes.count(201) == 10, codes
    assert codes.count(409) == 40
    d = await get_status(client, m["secret_key"], pid)
    assert d["amount_refunded"] == 10_000 and d["status"] == "refunded"
    h = await client.get("/v1/admin/ledger/health", headers=await admin_headers(client))
    assert h.json()["balanced"] is True


async def test_refund_signature_required(env: Sim, client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    pid = await paid_intent(env, client, m)
    r = await client.post(
        "/v1/refunds", headers=bearer(m["secret_key"]), json={"payment_intent": pid}
    )
    assert r.status_code == 401 and r.json()["code"] == "signature_missing"
    bad = {**bearer(m["secret_key"]), "X-Xaalis-Timestamp": "1", "X-Xaalis-Signature": "x"}
    r = await client.post("/v1/refunds", headers=bad, json={"payment_intent": pid})
    assert r.status_code == 401 and r.json()["code"] == "signature_invalid"


async def test_refund_idempotent_replay(env: Sim, client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    await paid_intent(env, client, m)
    pid = await paid_intent(env, client, m)
    r1 = await post_refund(client, m, pid, 1_000, key="rk")
    r2 = await post_refund(client, m, pid, 1_000, key="rk")
    assert r1.content == r2.content and r2.headers["idempotent-replayed"] == "true"
    assert (await get_status(client, m["secret_key"], pid))["amount_refunded"] == 1_000


async def test_refund_bola_other_merchant_404(env: Sim, client: httpx.AsyncClient) -> None:
    a = await make_merchant(client, "a")
    b = await make_merchant(client, "b")
    pid = await paid_intent(env, client, a)
    r = await post_refund(client, b, pid, 1_000)
    assert r.status_code == 404
