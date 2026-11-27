import asyncio
from datetime import UTC, date, datetime, timedelta

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

import operators.main as sim
from app.main import app
from app.reconciliation.service import get_statement_fetcher
from tests.conftest import admin_headers, bearer, make_merchant
from tests.support import Sim, paid_intent, sign_body

TODAY = datetime.now(UTC).date()
TOMORROW = TODAY + timedelta(days=1)


def use_statements(anomalies: bool) -> None:
    async def fetch(operator: str, day: date) -> str:
        return sim.build_statement(operator, day, anomalies=anomalies)

    app.dependency_overrides[get_statement_fetcher] = lambda: fetch


async def reconcile_and_settle(client: httpx.AsyncClient, as_of: date) -> dict:  # type: ignore[type-arg]
    h = await admin_headers(client)
    await client.post("/v1/admin/reconciliations", headers=h, json={"date": TODAY.isoformat()})
    r = await client.post("/v1/admin/settlements", headers=h, json={"date": as_of.isoformat()})
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


async def balance(client: httpx.AsyncClient, m: dict) -> dict:  # type: ignore[type-arg]
    r = await client.get("/v1/balance", headers=bearer(m["secret_key"]))
    assert r.status_code == 200
    return r.json()  # type: ignore[no-any-return]


async def payout(
    client: httpx.AsyncClient,
    m: dict,
    key: str | None = None,  # type: ignore[type-arg]
    signed: bool = True,
) -> httpx.Response:
    headers = bearer(m["secret_key"])
    if signed:
        headers.update(sign_body(m["signing_secret"], b""))
    if key:
        headers["Idempotency-Key"] = key
    return await client.post("/v1/payouts", headers=headers)


async def test_t_plus_1_settlement_only_for_reconciled_lines(
    env: Sim, client: httpx.AsyncClient
) -> None:
    use_statements(anomalies=False)
    m = await make_merchant(client)
    for _ in range(4):
        await paid_intent(env, client, m, phone="+221781234512")
    assert await balance(client, m) == {
        "object": "balance",
        "livemode": False,
        "currency": "XOF",
        "pending": 39_280,
        "available": 0,
        "paid_out": 0,
    }
    # même jour : pas encore T+1
    assert (await reconcile_and_settle(client, TODAY))["settled_intents"] == 0
    assert (await balance(client, m))["available"] == 0
    # J+1 : tout est rapproché -> disponible
    out = await reconcile_and_settle(client, TOMORROW)
    assert out == {"settled_intents": 4, "amount_moved": 39_280}
    b = await balance(client, m)
    assert (b["pending"], b["available"]) == (0, 39_280)
    # idempotent
    assert (await reconcile_and_settle(client, TOMORROW))["settled_intents"] == 0
    h = await client.get("/v1/admin/ledger/health", headers=await admin_headers(client))
    assert h.json()["balanced"] is True


async def test_unreconciled_lines_are_not_settled(env: Sim, client: httpx.AsyncClient) -> None:
    use_statements(anomalies=True)  # 3 lignes sur 4 ont un écart
    m = await make_merchant(client)
    for _ in range(4):
        await paid_intent(env, client, m, phone="+221781234512")
    out = await reconcile_and_settle(client, TOMORROW)
    assert out["settled_intents"] == 1 and out["amount_moved"] == 9_820
    b = await balance(client, m)
    assert (b["pending"], b["available"]) == (29_460, 9_820)


async def test_payout_empties_available_and_emits_event(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    use_statements(anomalies=False)
    m = await make_merchant(client)
    for _ in range(2):
        await paid_intent(env, client, m, phone="+221781234512")
    await reconcile_and_settle(client, TOMORROW)
    r = await payout(client, m)
    assert r.status_code == 201
    d = r.json()
    assert d["id"].startswith("po_") and d["amount"] == 19_640 and d["status"] == "paid"
    assert (await balance(client, m)) == {
        "object": "balance",
        "livemode": False,
        "currency": "XOF",
        "pending": 0,
        "available": 0,
        "paid_out": 19_640,
    }
    again = await payout(client, m)
    assert again.status_code == 409 and again.json()["code"] == "nothing_to_payout"
    from sqlalchemy import text

    n = (
        await session.execute(text("SELECT count(*) FROM outbox_events WHERE type = 'payout.paid'"))
    ).scalar_one()
    assert n == 1
    h = await client.get("/v1/admin/ledger/health", headers=await admin_headers(client))
    assert h.json()["balanced"] is True


async def test_payout_requires_signature_and_is_idempotent(
    env: Sim, client: httpx.AsyncClient
) -> None:
    use_statements(anomalies=False)
    m = await make_merchant(client)
    await paid_intent(env, client, m, phone="+221781234512")
    await reconcile_and_settle(client, TOMORROW)
    assert (await payout(client, m, signed=False)).status_code == 401
    r1 = await payout(client, m, key="pk1")
    r2 = await payout(client, m, key="pk1")
    assert r1.status_code == r2.status_code == 201 and r1.content == r2.content
    assert r2.headers["idempotent-replayed"] == "true"


async def test_concurrent_payouts_pay_only_once(env: Sim, client: httpx.AsyncClient) -> None:
    use_statements(anomalies=False)
    m = await make_merchant(client)
    for _ in range(2):
        await paid_intent(env, client, m, phone="+221781234512")
    await reconcile_and_settle(client, TOMORROW)
    results = await asyncio.gather(*[payout(client, m) for _ in range(8)])
    codes = sorted(r.status_code for r in results)
    assert codes == [201] + [409] * 7
    assert (await balance(client, m))["paid_out"] == 19_640


async def test_balance_is_isolated_per_merchant_and_environment(
    env: Sim, client: httpx.AsyncClient
) -> None:
    a = await make_merchant(client, "a")
    b = await make_merchant(client, "b")
    await paid_intent(env, client, a, phone="+221781234512")
    assert (await balance(client, a))["pending"] == 9_820
    assert (await balance(client, b))["pending"] == 0
    live = await client.get("/v1/balance", headers=bearer(a["live_secret_key"]))
    assert live.json()["pending"] == 0 and live.json()["livemode"] is True  # solde live étanche
