import json
import random
from collections.abc import AsyncIterator

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.events import emit_event
from app.payments.service import expire_due_intents
from app.webhooks.delivery import (
    MAX_ATTEMPTS,
    deliver_due,
    retry_delay,
    sign_payload,
)
from app.webhooks.ssrf import is_blocked_ip
from tests.conftest import bearer, make_merchant
from tests.support import Sim, new_intent, paid_intent, post_refund


@pytest.fixture
async def factory() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(settings.database_url, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


class Merchant:
    """Faux serveur marchand : enregistre les appels, peut échouer à la demande."""

    def __init__(self) -> None:
        self.calls: list[httpx.Request] = []
        self.status = 200

    def client(self) -> httpx.AsyncClient:
        def handler(request: httpx.Request) -> httpx.Response:
            self.calls.append(request)
            return httpx.Response(self.status)

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def register(
    client: httpx.AsyncClient,
    key: str,
    url: str = "http://shop.test/hook",
    events: list[str] | None = None,
) -> dict:  # type: ignore[type-arg]
    r = await client.post(
        "/v1/webhook-endpoints", headers=bearer(key), json={"url": url, "events": events or ["*"]}
    )
    assert r.status_code == 201, r.text
    return r.json()  # type: ignore[no-any-return]


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/hook",
        "http://localhost/hook",
        "http://10.1.2.3/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://192.168.0.10/x",
        "http://172.16.5.5/x",
        "http://[::1]/x",
        "http://0.0.0.0/x",
    ],
)
async def test_api7_ssrf_private_urls_refused_in_live(client: httpx.AsyncClient, url: str) -> None:
    m = await make_merchant(client)
    r = await client.post(
        "/v1/webhook-endpoints", headers=bearer(m["live_secret_key"]), json={"url": url}
    )
    assert r.status_code == 422 and r.json()["code"] == "invalid_webhook_url"


async def test_api7_private_url_allowed_in_test_and_public_ip_in_live(
    client: httpx.AsyncClient,
) -> None:
    m = await make_merchant(client)
    await register(client, m["secret_key"], "http://127.0.0.1:8200/webhooks")
    r = await client.post(
        "/v1/webhook-endpoints",
        headers=bearer(m["live_secret_key"]),
        json={"url": "https://8.8.8.8/hook"},
    )
    assert r.status_code == 201


def test_is_blocked_ip() -> None:
    assert is_blocked_ip("127.0.0.1") and is_blocked_ip("::ffff:10.0.0.1")
    assert not is_blocked_ip("8.8.8.8")


async def test_unknown_event_type_422(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    r = await client.post(
        "/v1/webhook-endpoints",
        headers=bearer(m["secret_key"]),
        json={"url": "http://shop.test/h", "events": ["nope"]},
    )
    assert r.status_code == 422


def test_retry_schedule_8_attempts_about_24h() -> None:
    class NoJitter(random.Random):
        def uniform(self, a: float, b: float) -> float:
            return 0.0

    total = sum(retry_delay(n, NoJitter()) for n in range(1, MAX_ATTEMPTS))
    assert MAX_ATTEMPTS == 8 and 23 * 3600 < total < 25 * 3600
    d = retry_delay(3, random.Random(1))
    assert 720 * 0.8 <= d <= 720 * 1.2


async def test_payment_succeeded_webhook_is_signed_and_delivered(
    env: Sim, client: httpx.AsyncClient, factory: async_sessionmaker[AsyncSession]
) -> None:
    m = await make_merchant(client)
    ep = await register(client, m["secret_key"], events=["payment.succeeded"])
    pid = await paid_intent(env, client, m)
    shop = Merchant()
    assert await deliver_due(factory, shop.client()) == 1
    (req,) = shop.calls
    body = req.content
    header = req.headers["x-xaalis-signature"]
    t, v1 = (p.split("=", 1)[1] for p in header.split(","))
    assert v1 == sign_payload(ep["secret"], int(t), body)  # secret propre à l'endpoint
    event = json.loads(body)
    assert event["type"] == "payment.succeeded" and event["id"].startswith("evt_")
    assert event["data"]["object"]["id"] == pid
    assert req.headers["x-xaalis-event-id"] == event["id"]
    ev = await client.get(f"/v1/webhook-events/{event['id']}", headers=bearer(m["secret_key"]))
    assert ev.json()["deliveries"][0]["status"] == "delivered"


async def test_endpoint_only_gets_subscribed_events(
    env: Sim, client: httpx.AsyncClient, factory: async_sessionmaker[AsyncSession]
) -> None:
    m = await make_merchant(client)
    await register(client, m["secret_key"], events=["refund.succeeded"])
    await paid_intent(env, client, m)
    shop = Merchant()
    assert await deliver_due(factory, shop.client()) == 0


async def test_retries_then_dead_letter_then_replay(
    env: Sim,
    client: httpx.AsyncClient,
    factory: async_sessionmaker[AsyncSession],
    session: AsyncSession,
) -> None:
    m = await make_merchant(client)
    await register(client, m["secret_key"])
    await paid_intent(env, client, m)
    shop = Merchant()
    shop.status = 500
    http = shop.client()
    for attempt in range(1, MAX_ATTEMPTS + 1):
        assert await deliver_due(factory, http) == 1
        row = (
            (await session.execute(text("SELECT status, attempts FROM webhook_deliveries")))
            .mappings()
            .one()
        )
        assert row["attempts"] == attempt
        if attempt < MAX_ATTEMPTS:
            assert row["status"] == "pending"
            # le backoff repousse bien la prochaine tentative dans le futur
            assert await deliver_due(factory, http) == 0
            await session.execute(text("UPDATE webhook_deliveries SET next_attempt_at = now()"))
            await session.commit()
    assert row["status"] == "dead"
    event_id = (await session.execute(text("SELECT id FROM outbox_events"))).scalar_one()
    r = await client.post(f"/v1/webhook-events/{event_id}/replay", headers=bearer(m["secret_key"]))
    assert r.status_code == 202 and r.json()["deliveries"] == 1
    shop.status = 200
    assert await deliver_due(factory, http) == 1
    row = (
        (await session.execute(text("SELECT status, attempts FROM webhook_deliveries")))
        .mappings()
        .one()
    )
    assert row["status"] == "delivered"


async def test_replay_bola_404(client: httpx.AsyncClient, session: AsyncSession) -> None:
    a = await make_merchant(client, "a")
    b = await make_merchant(client, "b")
    await session.execute(
        text(
            "INSERT INTO outbox_events (id, merchant_id, livemode, type, payload) "
            "VALUES ('evt_x', :m, false, 'payment.succeeded', '{}')"
        ),
        {"m": a["id"]},
    )
    await session.commit()
    r = await client.post("/v1/webhook-events/evt_x/replay", headers=bearer(b["secret_key"]))
    assert r.status_code == 404
    r = await client.post("/v1/webhook-events/evt_x/replay", headers=bearer(a["secret_key"]))
    assert r.status_code == 202


async def test_outbox_rollback_means_no_event(
    client: httpx.AsyncClient, session: AsyncSession
) -> None:
    m = await make_merchant(client)
    await register(client, m["secret_key"])
    await emit_event(session, m["id"], False, "payment.succeeded", {"id": "pi_x"})
    await session.rollback()  # la transaction métier est annulée
    for table in ("outbox_events", "webhook_deliveries"):
        n = (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one()
        assert n == 0


async def test_failed_refund_emits_no_event(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    m = await make_merchant(client)
    await register(client, m["secret_key"], events=["refund.succeeded"])
    pid = await paid_intent(env, client, m)
    r = await post_refund(client, m, pid, 99_999)  # refusé : rollback
    assert r.status_code == 409
    n = (
        await session.execute(
            text("SELECT count(*) FROM outbox_events WHERE type = 'refund.succeeded'")
        )
    ).scalar_one()
    assert n == 0


async def test_xg07_expiration_worker(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    env.hold = True
    m = await make_merchant(client)
    await register(client, m["secret_key"], events=["payment.expired"])
    created = await new_intent(client, m["secret_key"])
    processing = await new_intent(client, m["secret_key"], phone="+221781234512")
    await client.post(f"/v1/payment-intents/{processing}/confirm", headers=bearer(m["secret_key"]))
    fresh = await new_intent(client, m["secret_key"])
    await session.execute(
        text(
            "UPDATE payment_intents SET expires_at = now() - interval '1 second' "
            "WHERE id IN (:a, :b)"
        ),
        {"a": created, "b": processing},
    )
    await session.commit()
    assert await expire_due_intents(session) == 2
    rows = dict((await session.execute(text("SELECT id, status FROM payment_intents"))).all())
    assert rows[created] == rows[processing] == "expired" and rows[fresh] == "created"
    n = (
        await session.execute(
            text("SELECT count(*) FROM outbox_events WHERE type='payment.expired'")
        )
    ).scalar_one()
    assert n == 2
    assert await expire_due_intents(session) == 0  # idempotent


@pytest.mark.parametrize("url", ["http://[abc/hook", "http://host:notaport/x", "http://[::1/x"])
async def test_malformed_webhook_url_is_422_not_500(client: httpx.AsyncClient, url: str) -> None:
    m = await make_merchant(client)
    for key in (m["secret_key"], m["live_secret_key"]):
        r = await client.post("/v1/webhook-endpoints", headers=bearer(key), json={"url": url})
        assert r.status_code == 422 and r.json()["code"] == "invalid_webhook_url"
