from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict, Field

from app.auth import AdminAuth, Session
from app.errors import ApiError, ProblemDetails
from app.reconciliation.service import (
    StatementFetcher,
    get_report,
    get_statement_fetcher,
    reconcile_day,
    report_to_csv,
)

router = APIRouter(tags=["reconciliation"])
PROBLEMS: dict[int | str, dict[str, Any]] = {
    401: {"model": ProblemDetails},
    404: {"model": ProblemDetails},
}


class ReconciliationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    date: date
    # Optionnel : relevés CSV fournis directement (colonnes operator_ref,reference,amount,status),
    # utile pour tester avec des relevés piégés. Sinon on les télécharge sur le simulateur.
    statements: dict[str, Annotated[str, Field(max_length=5_000_000)]] = Field(default_factory=dict)


class ReconciliationAccepted(BaseModel):
    date: date
    status: str
    discrepancies: int


class Discrepancy(BaseModel):
    operator: str
    kind: str
    operator_ref: str | None
    intent_id: str | None
    ledger_amount: int | None
    statement_amount: int | None
    detail: str


class Alert(BaseModel):
    intent_id: str | None
    operator: str
    kind: str
    detail: str


class ReconciliationReport(BaseModel):
    date: date
    status: str
    summary: dict[str, Any]
    discrepancies: list[Discrepancy]
    alerts: list[Alert]


@router.post(
    "/v1/admin/reconciliations",
    response_model=ReconciliationAccepted,
    status_code=202,
    responses=PROBLEMS,
)
async def run_reconciliation(
    body: ReconciliationIn,
    _: AdminAuth,
    session: Session,
    fetcher: Annotated[StatementFetcher, Depends(get_statement_fetcher)],
) -> ReconciliationAccepted:
    unknown = set(body.statements) - {"gopay", "teranga", "ndiaga"}
    if unknown:
        raise ApiError(422, "validation_error", "Unprocessable", f"Unknown operators: {unknown}")
    out = await reconcile_day(session, body.date, fetcher, body.statements)
    s = out["summary"]
    n = s["missing_in_ledger"] + s["missing_in_statement"] + s["amount_mismatch"] + s["duplicate"]
    return ReconciliationAccepted(date=body.date, status=out["status"], discrepancies=n)


@router.get(
    "/v1/admin/reconciliations/{day}", response_model=ReconciliationReport, responses=PROBLEMS
)
async def reconciliation_report(day: date, _: AdminAuth, session: Session) -> ReconciliationReport:
    report = await get_report(session, day)
    if report is None:
        raise ApiError(404, "not_found", "Not found", "No reconciliation for this date")
    return ReconciliationReport(**report)


@router.get(
    "/v1/admin/reconciliations/{day}/export",
    responses={**PROBLEMS, 200: {"content": {"text/csv": {}}}},
)
async def reconciliation_export(day: date, _: AdminAuth, session: Session) -> Response:
    report = await get_report(session, day)
    if report is None:
        raise ApiError(404, "not_found", "Not found", "No reconciliation for this date")
    return Response(
        report_to_csv(report),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="reconciliation-{day}.csv"'},
    )
