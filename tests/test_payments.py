import httpx
import pytest

from tests.conftest import bearer, make_merchant

BODY = {
    "amount": 12345,
    "currency": "XOF",
    "payer_phone": "+221771234512",
    "metadata": {"order_id": "CMD-1"},
}


async def _create(client: httpx.AsyncClient, key: str, body: dict | None = None, **h: str):  # type: ignore[no-untyped-def,type-arg]
    return await client.post("/v1/payment-intents", headers={**bearer(key), **h}, json=body or BODY)


async def test_create_intent_shape(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    r = await _create(client, m["secret_key"])
    assert r.status_code == 201
    d = r.json()
    assert d["id"].startswith("pi_") and d["status"] == "created" and d["livemode"] is False
    assert (d["amount"], d["fee"], d["net"]) == (12345, 223, 12122)
    assert d["payer_phone"] == "+221 77 *** ** 12"
    assert d["metadata"] == {"order_id": "CMD-1"}


@pytest.mark.parametrize(
    "patch",
    [
        {"amount": 99},
        {"amount": 2_000_001},
        {"amount": 100.5},
        {"currency": "EUR"},
        {"payer_phone": "+33612345678"},
        {"unknown": 1},
    ],
)
async def test_xg01_02_03_validation_422(client: httpx.AsyncClient, patch: dict) -> None:  # type: ignore[type-arg]
    m = await make_merchant(client)
    r = await _create(client, m["secret_key"], {**BODY, **patch})
    assert r.status_code == 422
    assert r.json()["code"] == "validation_error"


async def test_pk_cannot_create_but_can_read(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    assert (await _create(client, m["public_key"])).status_code == 401
    pid = (await _create(client, m["secret_key"])).json()["id"]
    r = await client.get(f"/v1/payment-intents/{pid}", headers=bearer(m["public_key"]))
    assert r.status_code == 200


async def test_bola_other_merchant_gets_404(client: httpx.AsyncClient) -> None:
    a = await make_merchant(client, "a")
    b = await make_merchant(client, "b")
    pid = (await _create(client, a["secret_key"])).json()["id"]
    assert (
        await client.get(f"/v1/payment-intents/{pid}", headers=bearer(b["secret_key"]))
    ).status_code == 404
    assert (
        await client.post(f"/v1/payment-intents/{pid}/cancel", headers=bearer(b["secret_key"]))
    ).status_code == 404


async def test_cancel_then_invalid_transition(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    pid = (await _create(client, m["secret_key"])).json()["id"]
    r = await client.post(f"/v1/payment-intents/{pid}/cancel", headers=bearer(m["secret_key"]))
    assert r.status_code == 200 and r.json()["status"] == "canceled"
    r2 = await client.post(f"/v1/payment-intents/{pid}/cancel", headers=bearer(m["secret_key"]))
    assert r2.status_code == 409
    assert r2.json()["code"] == "invalid_transition"
    assert r2.json()["type"].endswith("/invalid-transition")


async def test_pagination_cursor_and_limit_cap(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    for _ in range(5):
        await _create(client, m["secret_key"])
    h = bearer(m["secret_key"])
    p1 = (await client.get("/v1/payment-intents?limit=2", headers=h)).json()
    assert len(p1["data"]) == 2 and p1["has_more"] is True
    p2 = (
        await client.get(
            f"/v1/payment-intents?limit=10&starting_after={p1['data'][-1]['id']}", headers=h
        )
    ).json()
    assert len(p2["data"]) == 3 and p2["has_more"] is False
    assert {x["id"] for x in p1["data"]}.isdisjoint({x["id"] for x in p2["data"]})
    assert (await client.get("/v1/payment-intents?limit=100000", headers=h)).status_code == 200


async def test_idempotency_replay_same_bytes(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    r1 = await _create(client, m["secret_key"], **{"Idempotency-Key": "k1"})
    r2 = await _create(client, m["secret_key"], **{"Idempotency-Key": "k1"})
    assert r1.status_code == r2.status_code == 201
    assert r1.content == r2.content
    assert r2.headers["idempotent-replayed"] == "true"
    assert "idempotent-replayed" not in r1.headers
    lst = (await client.get("/v1/payment-intents", headers=bearer(m["secret_key"]))).json()
    assert len(lst["data"]) == 1


async def test_idempotency_different_body_422(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    await _create(client, m["secret_key"], **{"Idempotency-Key": "k2"})
    r = await _create(client, m["secret_key"], {**BODY, "amount": 999}, **{"Idempotency-Key": "k2"})
    assert r.status_code == 422 and r.json()["code"] == "idempotency_key_reused"
