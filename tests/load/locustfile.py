"""Test de charge Locust : créations d'intent.

Objectif du sujet : 200 créations/s, p95 < 150 ms, 0 erreur hors 429.

Chaque utilisateur virtuel crée SON marchand (donc sa propre clé) : la limite XG-13 est de
100 requêtes/min PAR CLÉ, donc il faut au moins ~120 clés pour tenir 200 req/s sans 429.
Chaque requête vise un numéro de payeur différent (limite XG-13 : 20 créations/min/payeur).

Lancement (API sur http://localhost:8000, 2 minutes) :

    uv run locust -f tests/load/locustfile.py --headless -u 200 -r 50 -t 2m \
        --host http://localhost:8000 --csv docs/load-test-results
"""

import os
import random

from locust import HttpUser, constant_pacing, task

ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "admin@xaalis.sn")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "change-me-admin")
_counter = {"n": 0}


def random_phone() -> str:
    return "+2217" + "".join(random.choices("0123456789", k=8))  # noqa: S311


class MerchantUser(HttpUser):
    wait_time = constant_pacing(1)  # ~1 requête/s par utilisateur

    def on_start(self) -> None:
        _counter["n"] += 1
        token = self.client.post(
            "/v1/admin/token",
            json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD},
            name="setup:token",
        ).json()["access_token"]
        merchant = self.client.post(
            "/v1/admin/merchants",
            headers={"Authorization": f"Bearer {token}"},
            json={"name": f"load-{_counter['n']}", "email": f"load{random.getrandbits(48)}@x.sn"},  # noqa: S311
            name="setup:merchant",
        ).json()
        self.headers = {"Authorization": f"Bearer {merchant['secret_key']}"}

    @task
    def create_intent(self) -> None:
        with self.client.post(
            "/v1/payment-intents",
            headers=self.headers,
            json={"amount": 5000, "currency": "XOF", "payer_phone": random_phone()},
            name="POST /v1/payment-intents",
            catch_response=True,
        ) as resp:
            if resp.status_code in (201, 429):  # 429 = limite de débit voulue, pas une erreur
                resp.success()
            else:
                resp.failure(f"HTTP {resp.status_code}")
