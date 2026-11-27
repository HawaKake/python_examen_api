import asyncio
from urllib.parse import urlparse

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

import operators.main as sim
from app.operators_client.breaker import BreakerState
from tests.conftest import admin_headers, make_merchant
from tests.support import Sim, confirm, get_status, new_intent


async def test_full_payment_created_to_succeeded_with_ledger(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"])
    r = await confirm(client, m["secret_key"], pid)
    assert r.status_code == 202
    assert r.json()["status"] == "processing" and r.json()["operator"] == "ndiaga"  # moins cher
    await env.settle()
    d = await get_status(client, m["secret_key"], pid)
    assert d["status"] == "succeeded"
    bal = lambda a: session.execute(  # noqa: E731
        text("SELECT COALESCE(SUM(amount),0) FROM ledger_entries WHERE account = :a"), {"a": a}
    )
    assert (await bal(f"test:merchant_pending:{m['id']}")).scalar_one() == -9_820
    assert (await bal("test:xaalis_revenue")).scalar_one() == -180
    assert (await bal("test:operator_clearing:ndiaga")).scalar_one() == 10_000
    h = await client.get("/v1/admin/ledger/health", headers=await admin_headers(client))
    assert h.json()["balanced"] is True
    events = (
        (
            await session.execute(
                text("SELECT new_state FROM payment_events WHERE intent_id = :i ORDER BY id"),
                {"i": pid},
            )
        )
        .scalars()
        .all()
    )
    assert events == ["created", "processing", "succeeded"]


async def test_failed_callback_marks_failed_without_ledger(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    sim.state.config["ndiaga"].failure_rate = 1.0
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"])
    await confirm(client, m["secret_key"], pid)
    await env.settle()
    assert (await get_status(client, m["secret_key"], pid))["status"] == "failed"
    n = (await session.execute(text("SELECT count(*) FROM ledger_entries"))).scalar_one()
    assert n == 0


async def test_confirm_twice_is_409_and_idempotent_replay(
    env: Sim, client: httpx.AsyncClient
) -> None:
    env.hold = True
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"])
    r1 = await confirm(client, m["secret_key"], pid, **{"Idempotency-Key": "c1"})
    r2 = await confirm(client, m["secret_key"], pid, **{"Idempotency-Key": "c1"})
    assert r1.status_code == r2.status_code == 202 and r1.content == r2.content
    assert r2.headers["idempotent-replayed"] == "true"
    r3 = await confirm(client, m["secret_key"], pid)
    assert r3.status_code == 409 and r3.json()["code"] == "invalid_transition"
    assert len(sim.state.log) == 1  # un seul débit chez l'opérateur


async def test_failover_ndiaga_down_goes_to_gopay_without_double_debit(
    env: Sim, client: httpx.AsyncClient
) -> None:
    await env.chaos(operator="ndiaga", down=True)
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"])
    r = await confirm(client, m["secret_key"], pid)
    assert r.status_code == 202 and r.json()["operator"] == "gopay"
    await env.settle()
    assert (await get_status(client, m["secret_key"], pid))["status"] == "succeeded"
    assert [c["operator"] for c in sim.state.log if c["reference"] == pid] == ["gopay"]


async def test_breaker_opens_after_5_consecutive_failures(
    env: Sim, client: httpx.AsyncClient
) -> None:
    await env.chaos(operator="ndiaga", down=True)
    m = await make_merchant(client)
    for _ in range(3):  # 2 tentatives par confirmation -> 6 échecs >= 5
        pid = await new_intent(client, m["secret_key"], phone="+221771234500")
        await confirm(client, m["secret_key"], pid)
        await env.settle()
    assert env.gateway.breakers["ndiaga"].state is BreakerState.OPEN
    pid = await new_intent(client, m["secret_key"])
    r = await confirm(client, m["secret_key"], pid)
    assert r.json()["operator"] == "gopay"  # bascule immédiate, ndiaga n'est même plus appelé


async def test_all_operators_down_503_and_intent_stays_created(
    env: Sim, client: httpx.AsyncClient
) -> None:
    await env.chaos(operator="teranga", down=True)
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"], phone="+221761234512")
    r = await confirm(client, m["secret_key"], pid)
    assert r.status_code == 503 and r.json()["code"] == "operator_unavailable"
    assert (await get_status(client, m["secret_key"], pid))["status"] == "created"
    assert sim.state.log == []


async def test_callback_bad_signature_401(env: Sim, client: httpx.AsyncClient) -> None:
    r = await client.post(
        "/v1/operators/gopay/callback", content=b"{}", headers={"X-Operator-Signature": "bad"}
    )
    assert r.status_code == 401 and r.json()["code"] == "invalid_signature"


async def test_duplicate_callbacks_single_ledger_posting(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    sim.state.config["teranga"].duplicate_rate = 1.0  # Teranga envoie toujours 2 fois
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"], phone="+221761234512")
    r = await confirm(client, m["secret_key"], pid)
    assert r.json()["operator"] == "teranga"  # callback en x-www-form-urlencoded
    await env.settle()
    assert (await get_status(client, m["secret_key"], pid))["status"] == "succeeded"
    n_tx = (await session.execute(text("SELECT count(*) FROM ledger_transactions"))).scalar_one()
    n_cb = (await session.execute(text("SELECT count(*) FROM operator_callbacks"))).scalar_one()
    assert n_tx == 1 and n_cb == 1


async def test_concurrent_duplicate_callbacks_single_effect(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    env.hold = True
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"])
    await confirm(client, m["secret_key"], pid)
    await env.settle()
    url, body, headers = env.held[0]
    rs = await asyncio.gather(
        *[client.post(urlparse(url).path, content=body, headers=headers) for _ in range(10)]
    )
    outcomes = sorted(r.json()["status"] for r in rs)
    assert outcomes.count("processed") == 1 and outcomes.count("duplicate") == 9
    n_tx = (await session.execute(text("SELECT count(*) FROM ledger_transactions"))).scalar_one()
    assert n_tx == 1


async def test_xg07_late_callback_keeps_state_and_raises_alert(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    env.hold = True
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"])
    await confirm(client, m["secret_key"], pid)
    await env.settle()
    await session.execute(
        text("UPDATE payment_intents SET status = 'expired' WHERE id = :i"), {"i": pid}
    )
    await session.commit()
    (resp,) = await env.deliver_held()
    assert resp.status_code == 200 and resp.json()["status"] == "ignored"
    assert (await get_status(client, m["secret_key"], pid))["status"] == "expired"
    kinds = (await session.execute(text("SELECT kind FROM reconciliation_alerts"))).scalars().all()
    assert kinds == ["late_callback"]
    n = (await session.execute(text("SELECT count(*) FROM ledger_entries"))).scalar_one()
    assert n == 0


async def test_xg14_max_3_processing_per_payer(env: Sim, client: httpx.AsyncClient) -> None:
    env.hold = True
    m = await make_merchant(client)
    for _ in range(3):
        pid = await new_intent(client, m["secret_key"])
        assert (await confirm(client, m["secret_key"], pid)).status_code == 202
    pid = await new_intent(client, m["secret_key"])
    r = await confirm(client, m["secret_key"], pid)
    assert r.status_code == 429 and "retry-after" in r.headers
    assert (await get_status(client, m["secret_key"], pid))["status"] == "created"


async def test_simulator_rejects_wrong_prefix() -> None:
    sim.state = sim.SimState()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=sim.app), base_url="http://o"
    ) as c:
        r = await c.post(
            "/gopay/payments",
            json={
                "reference": "x",
                "phone": "+221761234512",
                "amount": 100,
                "callback_url": "http://x",
            },
        )
        assert r.status_code == 422
