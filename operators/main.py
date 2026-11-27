"""Simulateur des 3 opérateurs mobile money (latence, pannes, callbacks, doublons).

Lancé avec : uvicorn operators.main:app --port 8100
"""

import asyncio
import csv
import hashlib
import hmac
import io
import json
import random
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Literal
from urllib.parse import urlencode

import httpx
from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from app.config import settings

SECRET = settings.operator_secret  # même source (.env / variables) que la passerelle

OperatorName = Literal["gopay", "teranga", "ndiaga"]


@dataclass
class OperatorConfig:
    prefixes: frozenset[str]
    latency: tuple[float, float]  # secondes
    failure_rate: float
    duplicate_rate: float = 0.0
    form_encoded: bool = False
    down_until: float = 0.0
    forced_latency: float | None = None


def default_config() -> dict[str, OperatorConfig]:
    return {
        "gopay": OperatorConfig(frozenset({"77", "78"}), (1.0, 3.0), 0.05),
        "teranga": OperatorConfig(
            frozenset({"76", "70"}), (2.0, 10.0), 0.10, duplicate_rate=0.3, form_encoded=True
        ),
        "ndiaga": OperatorConfig(frozenset({"75", "77"}), (0.5, 2.0), 0.03),
    }


Sender = Callable[[str, bytes, dict[str, str]], Awaitable[None]]


async def http_sender(url: str, body: bytes, headers: dict[str, str]) -> None:
    async with httpx.AsyncClient(timeout=5.0) as client:
        for attempt in range(3):
            try:
                resp = await client.post(url, content=body, headers=headers)
                if resp.status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5 * (attempt + 1))


@dataclass
class SimState:
    config: dict[str, OperatorConfig] = field(default_factory=default_config)
    charges: dict[tuple[str, str], str] = field(default_factory=dict)  # (op, reference) -> ref
    sender: Sender = http_sender
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    log: list[dict[str, object]] = field(default_factory=list)  # débits acceptés
    records: dict[tuple[str, str], dict[str, object]] = field(default_factory=dict)  # relevés


state = SimState()
app = FastAPI(title="Xaalis operators simulator")


class ChargeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: str
    phone: str
    amount: int = Field(gt=0)
    callback_url: str


class ChaosIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operator: OperatorName
    down: bool | None = None
    down_for_seconds: float | None = Field(default=None, ge=0)
    latency_ms: int | None = Field(default=None, ge=0)
    failure_rate: float | None = Field(default=None, ge=0, le=1)
    duplicate_rate: float | None = Field(default=None, ge=0, le=1)


def sign(body: bytes) -> str:
    return hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def is_down(cfg: OperatorConfig) -> bool:
    return time.monotonic() < cfg.down_until


async def _send_callback(operator: str, ref: str, payload_in: ChargeIn) -> None:
    cfg = state.config[operator]
    delay = (
        cfg.forced_latency if cfg.forced_latency is not None else random.uniform(*cfg.latency)  # noqa: S311
    )
    await asyncio.sleep(delay)
    ok = random.random() >= cfg.failure_rate  # noqa: S311
    record = state.records.get((operator, payload_in.reference))
    if record is not None:
        record["status"] = "success" if ok else "failed"
    data = {
        "operator_ref": ref,
        "reference": payload_in.reference,
        "status": "success" if ok else "failed",
        "amount": payload_in.amount,
    }
    if cfg.form_encoded:
        body = urlencode(data).encode()
        ctype = "application/x-www-form-urlencoded"
    else:
        body = json.dumps(data).encode()
        ctype = "application/json"
    headers = {"Content-Type": ctype, "X-Operator-Signature": sign(body)}
    await state.sender(payload_in.callback_url, body, headers)
    if cfg.duplicate_rate and random.random() < cfg.duplicate_rate:  # noqa: S311
        await state.sender(payload_in.callback_url, body, headers)


@app.post("/{operator}/payments", status_code=202)
async def charge(operator: OperatorName, body: ChargeIn) -> dict[str, str]:
    cfg = state.config[operator]
    if is_down(cfg):
        raise HTTPException(503, "operator unavailable")
    if body.phone[4:6] not in cfg.prefixes:
        raise HTTPException(422, "prefix not served by this operator")
    key = (operator, body.reference)
    if key in state.charges:  # idempotence côté opérateur : même référence, pas de 2e débit
        return {"operator_ref": state.charges[key]}
    ref = f"{operator}_{uuid.uuid4().hex[:16]}"
    state.charges[key] = ref
    state.log.append({"operator": operator, "reference": body.reference, "amount": body.amount})
    state.records[key] = {
        "operator_ref": ref,
        "reference": body.reference,
        "amount": body.amount,
        "status": "pending",
        "day": datetime.now(UTC).date(),
    }
    task = asyncio.create_task(_send_callback(operator, ref, body))
    state.tasks.add(task)
    task.add_done_callback(state.tasks.discard)
    return {"operator_ref": ref}


@app.post("/_chaos")
async def chaos(body: ChaosIn) -> dict[str, object]:
    cfg = state.config[body.operator]
    if body.down is True:
        cfg.down_until = time.monotonic() + (body.down_for_seconds or 10**9)
    elif body.down is False:
        cfg.down_until = 0.0
    elif body.down_for_seconds is not None:
        cfg.down_until = time.monotonic() + body.down_for_seconds
    if body.latency_ms is not None:
        cfg.forced_latency = body.latency_ms / 1000
    if body.failure_rate is not None:
        cfg.failure_rate = body.failure_rate
    if body.duplicate_rate is not None:
        cfg.duplicate_rate = body.duplicate_rate
    return {"operator": body.operator, "down": is_down(cfg), "failure_rate": cfg.failure_rate}


@app.post("/_chaos/reset")
async def chaos_reset() -> dict[str, str]:
    state.config = default_config()
    state.charges.clear()
    state.log.clear()
    state.records.clear()
    return {"status": "reset"}


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


def build_statement(operator: str, day: date, anomalies: bool) -> str:
    """Relevé CSV d'un jour : operator_ref,reference,amount,status.

    Avec `anomalies`, on injecte (de façon déterministe, pour des démos reproductibles) :
    1re ligne retirée (-> missing_in_statement), 2e ligne au montant +100 (-> amount_mismatch),
    3e ligne dupliquée (-> duplicate), une ligne fantôme (-> missing_in_ledger).
    """
    rows = sorted(
        (
            r
            for (op, _), r in state.records.items()
            if op == operator and r["day"] == day and r["status"] in ("success", "failed")
        ),
        key=lambda r: str(r["operator_ref"]),
    )
    lines = [dict(r) for r in rows]
    if anomalies and lines:
        success_idx = [i for i, r in enumerate(lines) if r["status"] == "success"]
        out = list(lines)
        if len(success_idx) >= 2:
            out[success_idx[1]]["amount"] = int(str(out[success_idx[1]]["amount"])) + 100
        if len(success_idx) >= 3:
            out.insert(success_idx[2] + 1, dict(out[success_idx[2]]))
        if len(success_idx) >= 2:
            out.pop(success_idx[0])
        out.append(
            {
                "operator_ref": f"{operator}_ghost0001",
                "reference": "pi_GHOST",
                "amount": 5000,
                "status": "success",
            }
        )
        lines = out
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["operator_ref", "reference", "amount", "status"])
    for r in lines:
        w.writerow([r["operator_ref"], r["reference"], r["amount"], r["status"]])
    return buf.getvalue()


@app.get("/statements/{day}.csv")
async def statement(day: date, operator: OperatorName, anomalies: bool = True) -> Response:
    return Response(build_statement(operator, day, anomalies), media_type="text/csv")
