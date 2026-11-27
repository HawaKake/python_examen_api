import httpx
import pytest

from app.graphql_api.schema import Db
from tests.conftest import bearer, make_merchant
from tests.support import Sim, paid_intent, post_refund


async def gql(client: httpx.AsyncClient, key: str, query: str) -> httpx.Response:
    return await client.post("/graphql", headers=bearer(key), json={"query": query})


async def test_graphql_requires_secret_key(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    assert (await client.post("/graphql", json={"query": "{__typename}"})).status_code == 401
    r = await gql(client, m["public_key"], "{ successRate { total } }")
    assert r.status_code == 401
    assert (await gql(client, m["secret_key"], "{ successRate { total } }")).status_code == 200


async def test_dashboard_reporting(env: Sim, client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    await paid_intent(env, client, m, amount=10_000)
    pid = await paid_intent(env, client, m, amount=10_000)
    await post_refund(client, m, pid, 1_000)
    q = """{
      paymentIntents(status: "partially_refunded") { id status amountRefunded payerPhone
        refunds { amount } events { newState } }
      successRate(days: 7) { total succeeded failed rate }
      netRevenue(days: 7) { gross fees refunded net }
      dailyVolumes(days: 7) { operator count volume succeeded }
    }"""
    r = await gql(client, m["secret_key"], q)
    assert r.status_code == 200 and "errors" not in r.json(), r.text
    d = r.json()["data"]
    (one,) = d["paymentIntents"]
    assert one["id"] == pid and one["amountRefunded"] == 1_000
    assert one["payerPhone"] == "+221 77 *** ** 12"
    assert [e["newState"] for e in one["events"]] == [
        "created",
        "processing",
        "succeeded",
        "partially_refunded",
    ]
    assert [x["amount"] for x in one["refunds"]] == [1_000]
    assert d["successRate"] == {"total": 2, "succeeded": 2, "failed": 0, "rate": 1.0}
    assert d["netRevenue"] == {"gross": 20_000, "fees": 360, "refunded": 1_000, "net": 18_640}
    assert d["dailyVolumes"] == [
        {"operator": "ndiaga", "count": 2, "volume": 20_000, "succeeded": 2}
    ]


async def test_no_n_plus_one_with_dataloader(
    env: Sim, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"n": 0}
    original = Db.rows

    async def counting(self: Db, sql: str, params: dict) -> list:  # type: ignore[type-arg]
        calls["n"] += 1
        return await original(self, sql, params)

    monkeypatch.setattr(Db, "rows", counting)
    m = await make_merchant(client)
    q = "{ paymentIntents(limit: 100) { id events { newState } refunds { id } } }"
    await paid_intent(env, client, m, phone="+221781234512")
    calls["n"] = 0
    await gql(client, m["secret_key"], q)
    queries_with_1 = calls["n"]
    for _ in range(5):
        await paid_intent(env, client, m, phone="+221781234512")
    calls["n"] = 0
    r = await gql(client, m["secret_key"], q)
    assert len(r.json()["data"]["paymentIntents"]) == 6
    assert calls["n"] == queries_with_1 == 3  # 1 liste + 1 lot d'events + 1 lot de refunds


async def test_graphql_is_scoped_to_merchant_and_environment(
    env: Sim, client: httpx.AsyncClient
) -> None:
    a = await make_merchant(client, "a")
    b = await make_merchant(client, "b")
    pid = await paid_intent(env, client, a)
    q = f'{{ paymentIntent(id: "{pid}") {{ id }} paymentIntents {{ id }} }}'
    mine = (await gql(client, a["secret_key"], q)).json()["data"]
    assert mine["paymentIntent"]["id"] == pid and len(mine["paymentIntents"]) == 1
    for key in (b["secret_key"], a["live_secret_key"]):
        other = (await gql(client, key, q)).json()["data"]
        assert other["paymentIntent"] is None and other["paymentIntents"] == []


async def test_depth_limiter_active_and_schema_read_only(client: httpx.AsyncClient) -> None:
    from functools import partial

    from strawberry.extensions import QueryDepthLimiter

    from app.graphql_api.schema import schema

    limiters = [
        e for e in schema.extensions if isinstance(e, partial) and e.func is QueryDepthLimiter
    ]
    assert len(limiters) == 1 and limiters[0].keywords == {"max_depth": 6}  # API4
    m = await make_merchant(client)
    mut = await gql(client, m["secret_key"], "mutation { x }")
    assert "errors" in mut.json()  # lecture seule : aucune mutation
    get = await client.get("/graphql?query={__typename}", headers=bearer(m["secret_key"]))
    assert get.status_code in (400, 405)  # pas de requêtes GET
