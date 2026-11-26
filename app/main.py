from fastapi import FastAPI

from app.errors import install_error_handlers
from app.ledger.router import router as ledger_router
from app.merchants.router import router as merchants_router
from app.payments.callbacks import router as callbacks_router
from app.payments.router import router as payments_router

app = FastAPI(title="Xaalis Gateway", version="1.0.0")
install_error_handlers(app)
app.include_router(merchants_router)
app.include_router(payments_router)
app.include_router(callbacks_router)
app.include_router(ledger_router)


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
