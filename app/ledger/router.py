from fastapi import APIRouter
from pydantic import BaseModel

from app.auth import AdminAuth, Session
from app.ledger.service import ledger_health

router = APIRouter(tags=["admin"])


class LedgerHealthOut(BaseModel):
    balanced: bool
    total: int
    unbalanced_transactions: int


@router.get("/v1/admin/ledger/health", response_model=LedgerHealthOut)
async def health(_: AdminAuth, session: Session) -> LedgerHealthOut:
    h = await ledger_health(session)
    return LedgerHealthOut(
        balanced=h.balanced, total=h.total, unbalanced_transactions=h.unbalanced_transactions
    )
