"""Scénario de démonstration de la vidéo (5 minutes max).

    docker compose up --build        # dans un terminal
    uv run python scripts/demo.py    # dans un autre terminal

Étapes : 1) paiement réussi suivi en SSE  2) panne de Ndiaga Cash et bascule
3) remboursement partiel  4) webhook en dead letter puis rejoué
5) rapprochement avec écarts  6) règlement T+1 puis payout.
"""

import asyncio
import json
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402

from app.config import settings  # noqa: E402
from app.security import compute_signature  # noqa: E402

API = "http://localhost:8000"
OPERATORS = "http://localhost:8100"
MERCHANT = "http://localhost:8200"
KEY = {"Authorization": f"Bearer {settings.demo_secret_key}"}
api = httpx.Client(base_url=API, timeout=30)


def step(title: str) -> None:
    print(f"\n{'=' * 70}\n{title}\n{'=' * 70}", flush=True)


def show(label: str, value: object) -> None:
    print(f"  {label}: {value}", flush=True)


def sql(query: str, **params: object) -> list[tuple[object, ...]]:
    async def run() -> list[tuple[object, ...]]:
        engine = create_async_engine(settings.database_url)
        async with engine.begin() as conn:
            res = await conn.execute(text(query), params)
            rows = [tuple(r) for r in res.fetchall()] if res.returns_rows else []
        await engine.dispose()
        return rows

    return asyncio.run(run())


def new_intent(phone: str, amount: int = 10_000) -> str:
    r = api.post(
        "/v1/payment-intents",
        headers=KEY,
        json={"amount": amount, "currency": "XOF", "payer_phone": phone},
    )
    r.raise_for_status()
    return str(r.json()["id"])


def get_intent(pid: str) -> dict[str, object]:
    return dict(api.get(f"/v1/payment-intents/{pid}", headers=KEY).json())


def wait_for(pid: str, target: str, timeout: float = 30) -> dict[str, object]:
    end = time.time() + timeout
    while time.time() < end:
        data = get_intent(pid)
        if data["status"] == target:
            return data
        time.sleep(0.5)
    raise SystemExit(f"timeout: {pid} n'a pas atteint {target}")


def pay(phone: str, amount: int = 10_000) -> str:
    pid = new_intent(phone, amount)
    r = api.post(f"/v1/payment-intents/{pid}/confirm", headers=KEY)
    r.raise_for_status()
    wait_for(pid, "succeeded")
    return pid


def sse_follow(pid: str, out: list[str]) -> None:
    with httpx.stream(
        "GET", f"{API}/v1/payment-intents/{pid}/stream", headers=KEY, timeout=60
    ) as resp:
        event = ""
        for line in resp.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
                out.append(event)
                print(f"  [SSE] {event:15s} status={data.get('status')}", flush=True)


def signed(body: bytes) -> dict[str, str]:
    ts = str(int(time.time()))
    return {
        **KEY,
        "X-Xaalis-Timestamp": ts,
        "X-Xaalis-Signature": compute_signature(settings.demo_signing_secret, ts, body),
        "Content-Type": "application/json",
    }


def admin_headers() -> dict[str, str]:
    r = api.post(
        "/v1/admin/token", json={"email": settings.admin_email, "password": settings.admin_password}
    )
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def balance() -> dict[str, int]:
    b = api.get("/v1/balance", headers=KEY).json()
    return {k: b[k] for k in ("pending", "available", "paid_out")}


def main() -> None:
    step("0. Etat initial")
    show("API", api.get("/readyz").json())
    show("ledger", api.get("/v1/admin/ledger/health", headers=admin_headers()).json())
    httpx.post(f"{OPERATORS}/_chaos/reset")

    step("1. Paiement reussi, suivi en SSE")
    pid = new_intent("+221771234512")
    show("intent cree", pid)
    events: list[str] = []
    t = threading.Thread(target=sse_follow, args=(pid, events), daemon=True)
    t.start()
    time.sleep(1)
    r = api.post(f"/v1/payment-intents/{pid}/confirm", headers=KEY)
    show("confirm", f"{r.status_code} operateur={r.json()['operator']}")
    t.join(timeout=40)
    first = pid
    show("statut final", get_intent(pid)["status"])

    step("2. Panne de Ndiaga Cash et bascule vers Go Pay")
    httpx.post(f"{OPERATORS}/_chaos", json={"operator": "ndiaga", "down": True}).raise_for_status()
    show("chaos", "Ndiaga Cash est en panne (503)")
    for n in range(3):  # 3 paiements : Ndiaga echoue 2 fois par paiement, le disjoncteur s'ouvre
        pid2 = new_intent(f"+22177123459{n}")
        r = api.post(f"/v1/payment-intents/{pid2}/confirm", headers=KEY)
        show(
            f"confirm #{n + 1}",
            f"{r.status_code} operateur={r.json()['operator']}  (bascule, un seul debit)",
        )
        wait_for(pid2, "succeeded")
    metrics = httpx.get(f"{API}/metrics").text
    for line in metrics.splitlines():
        if line.startswith("xaalis_circuit_breaker_state"):
            show("disjoncteur (0=ferme 1=semi-ouvert 2=ouvert)", line)
    httpx.post(f"{OPERATORS}/_chaos", json={"operator": "ndiaga", "down": False})

    step("3. Remboursement partiel (signe HMAC)")
    body = json.dumps({"payment_intent": first, "amount": 2000}).encode()
    r = api.post(
        "/v1/refunds",
        content=body,
        headers={**signed(body), "Idempotency-Key": f"demo-{time.time()}"},
    )
    show("remboursement", f"{r.status_code} {r.json().get('id')} montant={r.json().get('amount')}")
    d = get_intent(first)
    show("intent", f"status={d['status']} amount_refunded={d['amount_refunded']}")

    step("4. Webhook en dead letter, puis rejoue")
    time.sleep(4)  # laisse partir les webhooks des etapes precedentes
    httpx.post(f"{MERCHANT}/_mode", json={"fail": True}).raise_for_status()
    show("merchant-demo", "simule une panne (HTTP 500)")
    pid3 = pay("+221781234512")
    event_id = str(
        sql(
            "SELECT id FROM outbox_events WHERE type = 'payment.succeeded' "
            "AND payload->'data'->'object'->>'id' = :p",
            p=pid3,
        )[0][0]
    )
    show("evenement", event_id)
    for _ in range(40):
        sql(
            "UPDATE webhook_deliveries SET next_attempt_at = now() "
            "WHERE event_id = :e AND status = 'pending'",
            e=event_id,
        )
        time.sleep(1.5)
        ev = api.get(f"/v1/webhook-events/{event_id}", headers=KEY).json()
        dl = ev["deliveries"][0]
        print(f"  tentative {dl['attempts']}/8 -> {dl['status']}  ({dl['last_error']})", flush=True)
        if dl["status"] == "dead":
            break
    show("resultat", "dead letter atteinte apres 8 tentatives")
    httpx.post(f"{MERCHANT}/_mode", json={"fail": False}).raise_for_status()
    show("merchant-demo", "de nouveau disponible")
    r = api.post(f"/v1/webhook-events/{event_id}/replay", headers=KEY)
    show("replay", f"{r.status_code} {r.json()}")
    for _ in range(20):
        time.sleep(1)
        dl = api.get(f"/v1/webhook-events/{event_id}", headers=KEY).json()["deliveries"][0]
        if dl["status"] == "delivered":
            break
    show("livraison apres replay", dl["status"])
    received = httpx.get(f"{MERCHANT}/events").json()
    show("evenements recus par le marchand", sorted(e["type"] for e in received))

    step("5. Rapprochement avec ecarts")
    for phone in ("+221781234501", "+221781234502", "+221781234503", "+221781234504"):
        pay(phone)  # volume Go Pay pour que les 4 types d'ecarts apparaissent
    today = datetime.now(UTC).date()
    adm = admin_headers()
    r = api.post("/v1/admin/reconciliations", headers=adm, json={"date": today.isoformat()})
    show("rapprochement", f"{r.status_code} {r.json()}")
    rep = api.get(f"/v1/admin/reconciliations/{today}", headers=adm).json()
    show("resume", {k: v for k, v in rep["summary"].items() if k != "errors"})
    for dsc in rep["discrepancies"]:
        print(
            f"  - {dsc['operator']:8s} {dsc['kind']:22s} ref={dsc['operator_ref']} "
            f"ledger={dsc['ledger_amount']} releve={dsc['statement_amount']}",
            flush=True,
        )
    show("export CSV", f"GET /v1/admin/reconciliations/{today}/export")

    step("6. Reglement T+1 puis payout")
    show("solde avant reglement", balance())
    tomorrow = today + timedelta(days=1)
    r = api.post("/v1/admin/settlements", headers=adm, json={"date": tomorrow.isoformat()})
    show("reglement (J+1)", r.json())
    show("solde apres reglement", balance())
    r = api.post("/v1/payouts", content=b"", headers=signed(b""))
    show("payout", f"{r.status_code} {r.json().get('amount')} XOF")
    show("solde final", balance())
    show("ledger", api.get("/v1/admin/ledger/health", headers=adm).json())
    print("\nDemo terminee.", flush=True)


if __name__ == "__main__":
    main()
