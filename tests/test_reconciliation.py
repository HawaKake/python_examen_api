from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

import operators.main as sim
from app.main import app
from app.reconciliation.compare import StatementFormatError, compare, parse_statement
from app.reconciliation.service import get_statement_fetcher
from tests.conftest import admin_headers, bearer, make_merchant
from tests.support import Sim, paid_intent

TODAY = datetime.now(UTC).date()
HEADER = "operator_ref,reference,amount,status\n"


def ledger(*rows: tuple[str, str, int]) -> list[dict[str, object]]:
    return [{"intent_id": i, "operator_ref": r, "amount": a} for i, r, a in rows]


def test_compare_clean() -> None:
    res = compare(
        ledger(("pi_1", "r1", 100), ("pi_2", "r2", 200)),
        HEADER + "r1,pi_1,100,success\nr2,pi_2,200,success\n",
    )
    assert res.findings == [] and sorted(res.matched_intent_ids) == ["pi_1", "pi_2"]


def test_compare_four_kinds() -> None:
    csv_text = (
        HEADER + "r2,pi_2,250,success\nr3,pi_3,300,success\nr3,pi_3,300,success\n"
        "r9,pi_9,900,success\nr5,pi_5,500,failed\n"
    )
    res = compare(ledger(("pi_1", "r1", 100), ("pi_2", "r2", 200), ("pi_3", "r3", 300)), csv_text)
    kinds = sorted(f.kind for f in res.findings)
    assert kinds == ["amount_mismatch", "duplicate", "missing_in_ledger", "missing_in_statement"]
    assert res.matched_intent_ids == []  # le doublon (r3) n'est pas considéré comme rapproché
    by_kind = {f.kind: f for f in res.findings}
    assert by_kind["amount_mismatch"].ledger_amount == 200
    assert by_kind["amount_mismatch"].statement_amount == 250
    assert by_kind["missing_in_ledger"].operator_ref == "r9"
    assert by_kind["missing_in_statement"].intent_id == "pi_1"


def test_compare_failed_rows_ignored() -> None:
    assert compare([], HEADER + "r1,pi_1,100,failed\n").findings == []


def test_bad_statement_format() -> None:
    with pytest.raises(StatementFormatError):
        parse_statement("a,b\n1,2\n")
    with pytest.raises(StatementFormatError):
        parse_statement(HEADER + "r1,pi_1,not-a-number,success\n")


@pytest.fixture
def fetcher_clean(env: Sim) -> None:
    async def fetch(operator: str, day: date) -> str:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=sim.app), base_url="http://o"
        ) as c:
            r = await c.get(
                f"/statements/{day}.csv", params={"operator": operator, "anomalies": "false"}
            )
            return r.text

    app.dependency_overrides[get_statement_fetcher] = lambda: fetch


async def reconcile(client: httpx.AsyncClient, day: date = TODAY, **body: object) -> httpx.Response:
    return await client.post(
        "/v1/admin/reconciliations",
        headers=await admin_headers(client),
        json={"date": day.isoformat(), **body},
    )


async def test_clean_day_has_no_discrepancies(
    env: Sim, client: httpx.AsyncClient, fetcher_clean: None, session: AsyncSession
) -> None:
    m = await make_merchant(client)
    for _ in range(3):
        await paid_intent(env, client, m, phone="+221781234512")
    r = await reconcile(client)
    assert r.status_code == 202 and r.json()["discrepancies"] == 0
    rep = (
        await client.get(f"/v1/admin/reconciliations/{TODAY}", headers=await admin_headers(client))
    ).json()
    assert rep["summary"]["matched"] == 3 and rep["discrepancies"] == []
    n = (
        await session.execute(
            text("SELECT count(*) FROM payment_intents WHERE reconciled_at IS NOT NULL")
        )
    ).scalar_one()
    assert n == 3


async def test_injected_anomalies_are_classified(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession
) -> None:
    m = await make_merchant(client)
    for _ in range(4):
        await paid_intent(env, client, m, phone="+221781234512")  # 4 paiements Go Pay

    async def fetch(operator: str, day: date) -> str:
        return sim.build_statement(operator, day, anomalies=True)

    app.dependency_overrides[get_statement_fetcher] = lambda: fetch
    r = await reconcile(client)
    assert r.json()["discrepancies"] == 4
    rep = (
        await client.get(f"/v1/admin/reconciliations/{TODAY}", headers=await admin_headers(client))
    ).json()
    s = rep["summary"]
    assert (
        s["missing_in_ledger"],
        s["missing_in_statement"],
        s["amount_mismatch"],
        s["duplicate"],
        s["matched"],
    ) == (1, 1, 1, 1, 1)
    kinds = sorted(d["kind"] for d in rep["discrepancies"])
    assert kinds == ["amount_mismatch", "duplicate", "missing_in_ledger", "missing_in_statement"]
    exp = await client.get(
        f"/v1/admin/reconciliations/{TODAY}/export", headers=await admin_headers(client)
    )
    assert exp.headers["content-type"].startswith("text/csv")
    assert exp.text.splitlines()[0].startswith("operator,kind,operator_ref")
    assert len(exp.text.strip().splitlines()) == 5


async def test_uploaded_trapped_statement(
    env: Sim, client: httpx.AsyncClient, fetcher_clean: None
) -> None:
    m = await make_merchant(client)
    pid = await paid_intent(env, client, m, phone="+221781234512")
    ref = (await client.get(f"/v1/payment-intents/{pid}", headers=bearer(m["secret_key"]))).json()
    assert ref["status"] == "succeeded"
    csv_text = HEADER + "gopay_unknown,pi_X,777,success\n"
    r = await reconcile(client, statements={"gopay": csv_text})
    assert r.json()["discrepancies"] == 2  # 1 manquant dans le relevé + 1 manquant dans le ledger


async def test_report_404_and_admin_only(client: httpx.AsyncClient) -> None:
    h = await admin_headers(client)
    assert (await client.get("/v1/admin/reconciliations/2020-01-01", headers=h)).status_code == 404
    m = await make_merchant(client)
    r = await client.post(
        "/v1/admin/reconciliations", headers=bearer(m["secret_key"]), json={"date": "2020-01-01"}
    )
    assert r.status_code == 401


async def test_xg07_late_callback_alert_in_report(
    env: Sim, client: httpx.AsyncClient, session: AsyncSession, fetcher_clean: None
) -> None:
    await session.execute(
        text("INSERT INTO merchants (id, name, email) VALUES ('m_x','x','x@x.sn')")
    )
    await session.execute(
        text(
            "INSERT INTO payment_intents (id, merchant_id, livemode, amount, currency, fee, net, "
            "status, payer_phone, expires_at) VALUES ('pi_x','m_x',false,1000,'XOF',100,900,'expired',"
            "'+221771234512', now())"
        )
    )
    await session.execute(
        text(
            "INSERT INTO reconciliation_alerts (intent_id, operator, kind, detail) "
            "VALUES ('pi_x','gopay','late_callback','late')"
        )
    )
    await session.commit()
    await reconcile(client)
    rep = (
        await client.get(f"/v1/admin/reconciliations/{TODAY}", headers=await admin_headers(client))
    ).json()
    assert [a["kind"] for a in rep["alerts"]] == ["late_callback"]


def test_tomorrow_is_after_today() -> None:
    assert TODAY + timedelta(days=1) > TODAY
