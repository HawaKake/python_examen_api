import asyncio
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

import operators.main as sim
from app.operators_client.client import OperatorGateway
from tests.conftest import bearer

PHONE_77 = "+221771234512"


@dataclass
class Sim:
    client: httpx.AsyncClient
    gateway: OperatorGateway
    hold: bool = False
    held: list[tuple[str, bytes, dict[str, str]]] = field(default_factory=list)

    async def chaos(self, **kw: object) -> None:
        r = await self.client_sim().post("/_chaos", json=kw)
        assert r.status_code == 200, r.text

    def client_sim(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=sim.app), base_url="http://operators"
        )

    async def settle(self) -> None:
        if sim.state.tasks:
            await asyncio.gather(*list(sim.state.tasks))

    async def deliver_held(self) -> list[httpx.Response]:
        out = []
        for url, body, headers in self.held:
            out.append(await self.client.post(urlparse(url).path, content=body, headers=headers))
        self.held.clear()
        return out


async def new_intent(
    client: httpx.AsyncClient, key: str, phone: str = PHONE_77, amount: int = 10_000
) -> str:
    r = await client.post(
        "/v1/payment-intents",
        headers=bearer(key),
        json={"amount": amount, "currency": "XOF", "payer_phone": phone},
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def confirm(client: httpx.AsyncClient, key: str, pid: str, **h: str) -> httpx.Response:
    return await client.post(f"/v1/payment-intents/{pid}/confirm", headers={**bearer(key), **h})


async def get_status(client: httpx.AsyncClient, key: str, pid: str) -> dict:  # type: ignore[type-arg]
    return (await client.get(f"/v1/payment-intents/{pid}", headers=bearer(key))).json()  # type: ignore[no-any-return]


async def paid_intent(
    env: Sim,
    client: httpx.AsyncClient,
    merchant: dict,
    amount: int = 10_000,  # type: ignore[type-arg]
    phone: str = PHONE_77,
) -> str:
    pid = await new_intent(client, merchant["secret_key"], phone=phone, amount=amount)
    r = await confirm(client, merchant["secret_key"], pid)
    assert r.status_code == 202, r.text
    await env.settle()
    assert (await get_status(client, merchant["secret_key"], pid))["status"] == "succeeded"
    return pid


def sign_body(signing_secret: str, body: bytes, ts: int | None = None) -> dict[str, str]:
    import time

    from app.security import compute_signature

    t = str(int(time.time()) if ts is None else ts)
    return {
        "X-Xaalis-Timestamp": t,
        "X-Xaalis-Signature": compute_signature(signing_secret, t, body),
    }


async def post_refund(
    client: httpx.AsyncClient,
    merchant: dict,
    pid: str,
    amount: int | None = None,  # type: ignore[type-arg]
    key: str | None = None,
) -> httpx.Response:
    import json

    payload: dict[str, object] = {"payment_intent": pid}
    if amount is not None:
        payload["amount"] = amount
    body = json.dumps(payload).encode()
    headers = {
        **bearer(merchant["secret_key"]),
        **sign_body(merchant["signing_secret"], body),
        "Content-Type": "application/json",
    }
    if key:
        headers["Idempotency-Key"] = key
    return await client.post("/v1/refunds", content=body, headers=headers)
