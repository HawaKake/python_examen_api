import httpx
import pytest

from app.config import settings
from app.observability import mask_phones_in_text, mask_phones_processor
from tests.conftest import bearer, make_merchant

BODY = {"amount": 5000, "currency": "XOF", "payer_phone": "+221771234512"}


def test_xg13_default_limits() -> None:
    assert settings.rate_limit_per_key == 100
    assert settings.rate_limit_payer_intents == 20


async def test_xg13_per_key_limit_429_with_retry_after(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "rate_limit_per_key", 5)
    m = await make_merchant(client)
    codes = [
        (await client.get("/v1/payment-intents", headers=bearer(m["secret_key"]))).status_code
        for _ in range(7)
    ]
    assert codes == [200] * 5 + [429] * 2
    r = await client.get("/v1/payment-intents", headers=bearer(m["secret_key"]))
    assert r.headers["content-type"].startswith("application/problem+json")
    assert r.json()["code"] == "rate_limited" and int(r.headers["retry-after"]) >= 1
    other = await make_merchant(client, "other")  # une autre clé n'est pas affectée
    assert (
        await client.get("/v1/payment-intents", headers=bearer(other["secret_key"]))
    ).status_code == 200


async def test_xg13_per_payer_creation_limit(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "rate_limit_payer_intents", 3)
    m = await make_merchant(client)
    h = bearer(m["secret_key"])
    codes = [
        (await client.post("/v1/payment-intents", headers=h, json=BODY)).status_code
        for _ in range(5)
    ]
    assert codes == [201, 201, 201, 429, 429]
    r = await client.post("/v1/payment-intents", headers=h, json=BODY)
    assert "retry-after" in r.headers
    other = {**BODY, "payer_phone": "+221781234512"}  # un autre payeur n'est pas limité
    assert (await client.post("/v1/payment-intents", headers=h, json=other)).status_code == 201


async def test_idempotent_replays_do_not_count_against_payer_limit(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "rate_limit_payer_intents", 2)
    m = await make_merchant(client)
    h = {**bearer(m["secret_key"]), "Idempotency-Key": "same"}
    codes = [
        (await client.post("/v1/payment-intents", headers=h, json=BODY)).status_code
        for _ in range(6)
    ]
    assert codes == [201] * 6


async def test_api4_body_size_limit_413(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "max_body_bytes", 200)
    m = await make_merchant(client)
    big = {**BODY, "metadata": {"k": "x" * 500}}
    r = await client.post("/v1/payment-intents", headers=bearer(m["secret_key"]), json=big)
    assert r.status_code == 413 and r.json()["code"] == "payload_too_large"


async def test_probes_and_metrics(client: httpx.AsyncClient) -> None:
    assert (await client.get("/healthz")).json() == {"status": "ok"}
    assert (await client.get("/readyz")).json() == {"status": "ready"}
    m = await make_merchant(client)
    await client.post("/v1/payment-intents", headers=bearer(m["secret_key"]), json=BODY)
    text = (await client.get("/metrics")).text
    assert 'xaalis_http_requests_total{method="POST",route="/v1/payment-intents"' in text
    assert "xaalis_http_request_duration_seconds_bucket" in text
    assert 'xaalis_payment_intents{operator="none",status="created"} 1.0' in text
    for operator in ("gopay", "teranga", "ndiaga"):
        assert f'xaalis_circuit_breaker_state{{operator="{operator}"}} 0.0' in text
    assert "xaalis_webhook_queue_depth" in text
    assert "xaalis_reconciliation_discrepancies" in text


async def test_request_id_generated_and_echoed(client: httpx.AsyncClient) -> None:
    r = await client.get("/healthz")
    assert r.headers["x-request-id"].startswith("req_")
    r = await client.get("/healthz", headers={"X-Request-Id": "trace-42"})
    assert r.headers["x-request-id"] == "trace-42"


def test_xg03_phone_masked_in_logs() -> None:
    assert mask_phones_in_text("paiement de +221771234512 ok") == "paiement de +221 77 *** ** 12 ok"
    assert mask_phones_in_text("+221 77 123 45 12".replace(" ", "")) == "+221 77 *** ** 12"
    out = mask_phones_processor(
        None, "info", {"event": "x", "payer": "+221781234567", "nested": {"p": ["+221701234599"]}}
    )
    assert "+221781234567" not in str(out) and "+221701234599" not in str(out)
    assert out["payer"] == "+221 78 *** ** 67"


async def test_openapi_exposes_contract_paths(client: httpx.AsyncClient) -> None:
    spec = (await client.get("/openapi.json")).json()
    for path in (
        "/v1/payment-intents",
        "/v1/payment-intents/{intent_id}/stream",
        "/v1/refunds",
        "/v1/balance",
        "/v1/payouts",
        "/healthz",
        "/readyz",
        "/metrics",
        "/v1/admin/ledger/health",
        "/v1/api-keys/rotate",
    ):
        assert path in spec["paths"], path


@pytest.mark.parametrize(
    "path",
    [
        "/v1/payment-intents?status=%00",
        "/v1/payment-intents/%00",
        "/v1/payment-intents?starting_after=a%00b",
    ],
)
async def test_nul_in_url_is_422_not_500(client: httpx.AsyncClient, path: str) -> None:
    m = await make_merchant(client)
    r = await client.get(path, headers=bearer(m["secret_key"]))
    assert r.status_code == 422 and r.json()["code"] == "validation_error"


async def test_nul_in_body_is_422_not_500(client: httpx.AsyncClient) -> None:
    m = await make_merchant(client)
    bad = {**BODY, "metadata": {"k": "a\u0000b"}}
    r = await client.post("/v1/payment-intents", headers=bearer(m["secret_key"]), json=bad)
    assert r.status_code == 422
    key = {"name": "x\u0000", "email": "a@b.sn"}
    from tests.conftest import admin_headers

    r = await client.post("/v1/admin/merchants", headers=await admin_headers(client), json=key)
    assert r.status_code == 422


async def test_pool_exhaustion_returns_503_not_500(client: httpx.AsyncClient) -> None:
    """Sous surcharge, plus de connexion disponible : 503 + Retry-After (délestage), jamais 500."""
    from collections.abc import AsyncIterator

    from sqlalchemy.exc import TimeoutError as PoolTimeoutError
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.db import get_session
    from app.main import app

    async def exhausted() -> AsyncIterator[AsyncSession]:
        raise PoolTimeoutError("QueuePool limit reached")
        yield  # pragma: no cover

    app.dependency_overrides[get_session] = exhausted
    r = await client.get("/readyz")
    assert r.status_code == 503
    r = await client.get("/v1/payment-intents", headers={"Authorization": "Bearer sk_test_x"})
    assert r.status_code == 503 and r.json()["code"] == "service_overloaded"
    assert r.headers["retry-after"] == "1"
