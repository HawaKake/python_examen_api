import httpx

from tests.conftest import admin_headers, bearer, make_merchant


async def test_merchant_creation_returns_keys_once(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    assert m["secret_key"].startswith("sk_test_")
    assert m["public_key"].startswith("pk_test_")
    assert m["id"].startswith("m_")


async def test_admin_required(client: httpx.AsyncClient) -> None:
    r = await client.post("/v1/admin/merchants", json={"name": "x", "email": "x@y.sn"})
    assert r.status_code == 401
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["code"] == "unauthorized"


async def test_merchant_key_cannot_use_admin(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    r = await client.get("/v1/admin/merchants", headers=bearer(m["secret_key"]))
    assert r.status_code == 401


async def test_ledger_health_admin(client: httpx.AsyncClient) -> None:
    r = await client.get("/v1/admin/ledger/health", headers=await admin_headers(client))
    assert r.status_code == 200 and r.json()["balanced"] is True


async def test_rotation_old_key_still_valid_24h(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    old = m["secret_key"]
    r = await client.post("/v1/api-keys/rotate", headers=bearer(old))
    assert r.status_code == 201
    new = r.json()["secret_key"]
    assert new != old
    for key in (old, new):
        r2 = await client.get("/v1/payment-intents", headers=bearer(key))
        assert r2.status_code == 200


async def test_rotation_old_key_expires(client: httpx.AsyncClient, session) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import text

    m = await make_merchant(client)
    old = m["secret_key"]
    await client.post("/v1/api-keys/rotate", headers=bearer(old))
    await session.execute(
        text(
            "UPDATE api_keys SET expires_at = now() - interval '1 minute' "
            "WHERE expires_at IS NOT NULL"
        )
    )
    await session.commit()
    r = await client.get("/v1/payment-intents", headers=bearer(old))
    assert r.status_code == 401


async def test_xg12_test_and_live_are_isolated(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    body = {"amount": 5000, "currency": "XOF", "payer_phone": "+221771234512"}
    r = await client.post("/v1/payment-intents", headers=bearer(m["secret_key"]), json=body)
    pid = r.json()["id"]
    r_live = await client.get(f"/v1/payment-intents/{pid}", headers=bearer(m["live_secret_key"]))
    assert r_live.status_code == 404  # 404 et pas 403
    live_list = await client.get("/v1/payment-intents", headers=bearer(m["live_secret_key"]))
    assert live_list.json()["data"] == []
