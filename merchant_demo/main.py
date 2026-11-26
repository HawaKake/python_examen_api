"""Marchand de démonstration : reçoit les webhooks Xaalis et VÉRIFIE leur signature.

Lancé avec : uvicorn merchant_demo.main:app --port 8200
"""

import hashlib
import hmac
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from app.config import settings

TOLERANCE_SECONDS = 300
app = FastAPI(title="Merchant demo")
received: dict[str, dict[str, Any]] = {}  # event_id -> événement (déduplication)
mode = {"fail": False}


class Mode(BaseModel):
    fail: bool


def verify(header: str, body: bytes, secret: str) -> bool:
    try:
        parts = dict(p.split("=", 1) for p in header.split(","))
        ts, sig = int(parts["t"]), parts["v1"]
    except (KeyError, ValueError):
        return False
    if abs(time.time() - ts) > TOLERANCE_SECONDS:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, sig)


@app.post("/webhooks")
async def webhooks(request: Request) -> dict[str, str]:
    body = await request.body()
    if not verify(
        request.headers.get("x-xaalis-signature", ""), body, settings.demo_webhook_secret
    ):
        raise HTTPException(400, "invalid signature")
    if mode["fail"]:
        raise HTTPException(500, "simulated merchant outage")  # pour montrer retry + dead letter
    import json

    event = json.loads(body)
    # L'ordre n'est pas garanti et un événement peut arriver plusieurs fois :
    # on déduplique sur l'id et on s'appuie sur l'état courant (GET /v1/payment-intents/{id}).
    already = event["id"] in received
    received.setdefault(event["id"], event)
    return {"status": "duplicate" if already else "received"}


@app.get("/events")
async def events() -> list[dict[str, Any]]:
    return list(received.values())


@app.post("/_mode")
async def set_mode(body: Mode) -> dict[str, bool]:
    mode["fail"] = body.fail
    return mode


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}
