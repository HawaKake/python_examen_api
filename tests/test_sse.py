import asyncio
import json

import httpx

from app.config import settings
from tests.conftest import bearer, make_merchant
from tests.support import Sim, new_intent


def parse_sse(text: str) -> list[tuple[str, dict]]:  # type: ignore[type-arg]
    out = []
    for block in text.strip().split("\n\n"):
        lines = [ln for ln in block.splitlines() if not ln.startswith(":")]
        if not lines:
            continue
        event = next(ln[7:] for ln in lines if ln.startswith("event: "))
        data = next(ln[6:] for ln in lines if ln.startswith("data: "))
        out.append((event, json.loads(data)))
    return out


async def test_stream_pushes_each_state_change_until_terminal(
    env: Sim, client: httpx.AsyncClient, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(settings, "sse_poll_seconds", 0.05)
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"])

    async def consume() -> httpx.Response:
        return await client.get(
            f"/v1/payment-intents/{pid}/stream", headers=bearer(m["public_key"])
        )

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.2)
    r = await client.post(f"/v1/payment-intents/{pid}/cancel", headers=bearer(m["secret_key"]))
    assert r.status_code == 200
    resp = await asyncio.wait_for(task, timeout=5)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = parse_sse(resp.text)
    assert events[0][0] == "snapshot" and events[0][1]["status"] == "created"
    assert events[0][1]["payer_phone"] == "+221 77 *** ** 12"  # masqué
    assert events[-1][0] == "status_changed" and events[-1][1]["status"] == "canceled"
    assert events[-1][1]["old_status"] == "created"


async def test_stream_of_terminal_intent_closes_immediately(
    env: Sim, client: httpx.AsyncClient
) -> None:
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"])
    await client.post(f"/v1/payment-intents/{pid}/cancel", headers=bearer(m["secret_key"]))
    r = await client.get(f"/v1/payment-intents/{pid}/stream", headers=bearer(m["secret_key"]))
    assert [e[0] for e in parse_sse(r.text)] == ["snapshot"]


async def test_stream_auth_bola_and_live_isolation(env: Sim, client: httpx.AsyncClient) -> None:
    a = await make_merchant(client, "a")
    b = await make_merchant(client, "b")
    pid = await new_intent(client, a["secret_key"])
    assert (await client.get(f"/v1/payment-intents/{pid}/stream")).status_code == 401
    r = await client.get(f"/v1/payment-intents/{pid}/stream", headers=bearer(b["secret_key"]))
    assert r.status_code == 404
    r = await client.get(f"/v1/payment-intents/{pid}/stream", headers=bearer(a["live_secret_key"]))
    assert r.status_code == 404  # XG-12


async def test_stream_closes_when_payment_succeeds(
    env: Sim, client: httpx.AsyncClient, monkeypatch
) -> None:  # type: ignore[no-untyped-def]
    from tests.support import confirm

    monkeypatch.setattr(settings, "sse_poll_seconds", 0.05)
    env.hold = True  # le callback de l'opérateur est retenu : l'intent reste `processing`
    m = await make_merchant(client)
    pid = await new_intent(client, m["secret_key"])
    await confirm(client, m["secret_key"], pid)
    await env.settle()

    async def consume() -> httpx.Response:
        return await client.get(
            f"/v1/payment-intents/{pid}/stream", headers=bearer(m["secret_key"])
        )

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.2)
    await env.deliver_held()  # l'opérateur confirme le paiement
    resp = await asyncio.wait_for(task, timeout=5)
    events = parse_sse(resp.text)
    assert [e[0] for e in events] == ["snapshot", "status_changed"]
    assert events[0][1]["status"] == "processing" and events[1][1]["status"] == "succeeded"
