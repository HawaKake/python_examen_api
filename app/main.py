from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.config import settings
from app.db import SessionLocal
from app.errors import install_error_handlers
from app.graphql_api.schema import graphql_router
from app.ledger.router import router as ledger_router
from app.merchants.router import router as merchants_router
from app.metrics import router as ops_router
from app.observability import configure_logging, install_middlewares
from app.payments.callbacks import router as callbacks_router
from app.payments.router import router as payments_router
from app.payments.stream import router as stream_router
from app.payouts.router import router as payouts_router
from app.reconciliation.router import router as reconciliation_router
from app.refunds.router import router as refunds_router
from app.seed import seed_demo
from app.webhooks.router import router as webhooks_router


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    if settings.seed_demo:
        async with SessionLocal() as session:
            await seed_demo(session)
    yield


app = FastAPI(title="Xaalis Gateway", version="1.0.0", lifespan=lifespan)
configure_logging()
install_error_handlers(app)
install_middlewares(app)
app.include_router(merchants_router)
app.include_router(payments_router)
app.include_router(callbacks_router)
app.include_router(stream_router)
app.include_router(ops_router)
app.include_router(graphql_router, prefix="/graphql")
app.include_router(refunds_router)
app.include_router(payouts_router)
app.include_router(reconciliation_router)
app.include_router(webhooks_router)
app.include_router(ledger_router)
