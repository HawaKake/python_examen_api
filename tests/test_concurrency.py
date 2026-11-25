import asyncio

import httpx

from tests.conftest import bearer, make_merchant


async def test_20_concurrent_requests_same_idempotency_key_one_intent(
    client: httpx.AsyncClient,
) -> None:
    m = await make_merchant(client)
    body = {"amount": 5000, "currency": "XOF", "payer_phone": "+221771234512"}
    headers = {**bearer(m["secret_key"]), "Idempotency-Key": "same-key"}
    results = await asyncio.gather(
        *[client.post("/v1/payment-intents", headers=headers, json=body) for _ in range(20)]
    )
    assert {r.status_code for r in results} == {201}
    assert len({r.json()["id"] for r in results}) == 1
    assert len({r.content for r in results}) == 1
    lst = await client.get("/v1/payment-intents", headers=bearer(m["secret_key"]))
    assert len(lst.json()["data"]) == 1
