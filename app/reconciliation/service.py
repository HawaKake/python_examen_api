import csv
import io
import json
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dates import day_start
from app.operators_client.routing import OPERATORS
from app.reconciliation.compare import KINDS, StatementFormatError, compare

DAKAR_TZ = "Africa/Dakar"  # XG-15 : jours calculés en heure de Dakar (UTC+0), stockage en UTC

StatementFetcher = Callable[[str, date], Awaitable[str]]


async def http_statement_fetcher(operator: str, day: date) -> str:
    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(
            f"{settings.operators_url}/statements/{day.isoformat()}.csv",
            params={"operator": operator, "anomalies": str(settings.statement_anomalies).lower()},
        )
        resp.raise_for_status()
        return resp.text


def get_statement_fetcher() -> StatementFetcher:
    return http_statement_fetcher


DAY_FILTER = (
    "succeeded_at >= CAST(:d AS timestamp) AT TIME ZONE 'Africa/Dakar' "
    "AND succeeded_at < (CAST(:d AS timestamp) + interval '1 day') AT TIME ZONE 'Africa/Dakar'"
)


async def ledger_rows_for_day(
    session: AsyncSession, operator: str, day: date
) -> list[dict[str, Any]]:
    rows = await session.execute(
        text(
            "SELECT id AS intent_id, operator_ref, amount FROM payment_intents "
            f"WHERE operator = :o AND operator_ref IS NOT NULL AND {DAY_FILTER} "
            "AND status IN ('succeeded','partially_refunded','refunded') ORDER BY id"
        ),
        {"o": operator, "d": day_start(day)},
    )
    return [dict(r) for r in rows.mappings()]


async def reconcile_day(
    session: AsyncSession,
    day: date,
    fetcher: StatementFetcher,
    provided: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Rapproche le ledger et les relevés d'un jour, enregistre les écarts, marque les lignes
    rapprochées sans écart (condition du règlement T+1)."""
    provided = provided or {}
    await session.execute(
        text("DELETE FROM reconciliation_discrepancies WHERE day = :d"), {"d": day}
    )
    summary: dict[str, Any] = {k: 0 for k in KINDS}
    summary["matched"] = 0
    errors: dict[str, str] = {}
    for operator in OPERATORS:
        try:
            csv_text = provided.get(operator) or await fetcher(operator, day)
            result = compare(await ledger_rows_for_day(session, operator, day), csv_text)
        except (StatementFormatError, httpx.HTTPError) as exc:
            errors[operator] = str(exc)
            continue
        for f in result.findings:
            summary[f.kind] += 1
            await session.execute(
                text(
                    "INSERT INTO reconciliation_discrepancies (day, operator, kind, operator_ref, "
                    "intent_id, ledger_amount, statement_amount, detail) "
                    "VALUES (:d, :o, :k, :r, :i, :la, :sa, :de)"
                ),
                {
                    "d": day,
                    "o": operator,
                    "k": f.kind,
                    "r": f.operator_ref,
                    "i": f.intent_id,
                    "la": f.ledger_amount,
                    "sa": f.statement_amount,
                    "de": f.detail,
                },
            )
        if result.matched_intent_ids:
            await session.execute(
                text(
                    "UPDATE payment_intents SET reconciled_at = now() "
                    "WHERE id = ANY(:ids) AND reconciled_at IS NULL"
                ),
                {"ids": result.matched_intent_ids},
            )
        summary["matched"] += len(result.matched_intent_ids)
    summary["errors"] = errors
    status = "completed" if not errors else "partial"
    await session.execute(
        text(
            "INSERT INTO reconciliations (day, status, summary) VALUES (:d, :s, CAST(:m AS jsonb)) "
            "ON CONFLICT (day) DO UPDATE SET status = :s, summary = CAST(:m AS jsonb), ran_at = now()"
        ),
        {"d": day, "s": status, "m": json.dumps(summary)},
    )
    await session.commit()
    return {"day": day, "status": status, "summary": summary}


async def get_report(session: AsyncSession, day: date) -> dict[str, Any] | None:
    run = (
        (
            await session.execute(
                text("SELECT day, status, summary, ran_at FROM reconciliations WHERE day = :d"),
                {"d": day},
            )
        )
        .mappings()
        .first()
    )
    if run is None:
        return None
    rows = (
        (
            await session.execute(
                text(
                    "SELECT operator, kind, operator_ref, intent_id, ledger_amount, statement_amount, "
                    "detail FROM reconciliation_discrepancies WHERE day = :d ORDER BY kind, id"
                ),
                {"d": day},
            )
        )
        .mappings()
        .all()
    )
    alerts = (
        (
            await session.execute(
                text(
                    "SELECT intent_id, operator, kind, detail FROM reconciliation_alerts "
                    f"WHERE created_at >= CAST(:d AS timestamp) AT TIME ZONE '{DAKAR_TZ}' "
                    f"AND created_at < (CAST(:d AS timestamp) + interval '1 day') AT TIME ZONE '{DAKAR_TZ}' "
                    "ORDER BY id"
                ),
                {"d": day_start(day)},
            )
        )
        .mappings()
        .all()
    )
    return {
        "date": run["day"],
        "status": run["status"],
        "summary": run["summary"],
        "discrepancies": [dict(r) for r in rows],
        "alerts": [dict(a) for a in alerts],
    }


def report_to_csv(report: dict[str, Any]) -> str:
    out = io.StringIO()
    cols = [
        "operator",
        "kind",
        "operator_ref",
        "intent_id",
        "ledger_amount",
        "statement_amount",
        "detail",
    ]
    w = csv.DictWriter(out, fieldnames=cols)
    w.writeheader()
    for d in report["discrepancies"]:
        w.writerow({c: d[c] for c in cols})
    return out.getvalue()
