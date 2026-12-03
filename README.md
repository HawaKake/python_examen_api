# Xaalis Gateway

Passerelle de paiement multi-opérateurs (projet fintech, ISM). Le marchand intègre **une seule API** ;
la passerelle route chaque paiement vers l'opérateur de mobile money simulé (Go Pay, Teranga Money,
Ndiaga Cash), suit son cycle de vie jusqu'à la confirmation asynchrone, tient un **grand livre en
partie double**, notifie le marchand par **webhooks signés**, rapproche chaque jour ses écritures
avec les relevés des opérateurs et règle le marchand en T+1.

- Vidéo de démonstration (5 min) : **_à compléter : lien YouTube non répertorié ou Drive_**
- Architecture : [ARCHITECTURE.md](ARCHITECTURE.md) · Décisions : [docs/adr/](docs/adr/)
- Test de charge : [docs/load-test.md](docs/load-test.md) · Rapprochement : [docs/reconciliation-sample/](docs/reconciliation-sample/)
- Usage de l'IA : [AI_USAGE.md](AI_USAGE.md) · Contrat d'API : [openapi.json](openapi.json)

## Installation en une commande

Prérequis : Docker Desktop lancé.

```bash
docker compose up --build
```

Les migrations Alembic et le jeu de données de démo s'appliquent automatiquement. Services :

| Service | Rôle | Port |
|---|---|---|
| `api` | API FastAPI (REST + GraphQL + SSE) | 8000 |
| `worker` | expiration des intents, envoi/relance des webhooks, rapprochement et règlement nocturnes | – |
| `operators` | simulateur des 3 opérateurs (latence, pannes, callbacks, relevés CSV) | 8100 |
| `db` | PostgreSQL 16 | 5433 (hôte) |
| `redis` | limites de débit | 6379 |
| `merchant-demo` | marchand de démo : reçoit et **vérifie** les webhooks | 8200 |

Vérification : `curl http://localhost:8000/readyz` (sous PowerShell : `curl.exe`). Documentation
interactive de l'API : http://localhost:8000/docs. Métriques Prometheus : http://localhost:8000/metrics.

## Variables d'environnement

Copier `.env.example` en `.env` (jamais commité). Le compose fonctionne aussi sans `.env`
(valeurs par défaut de développement).

| Variable | Rôle |
|---|---|
| `DATABASE_URL` | connexion PostgreSQL (`postgresql+asyncpg://…`) |
| `KEY_PEPPER` | poivre du hachage des clés d'API |
| `JWT_SECRET` | signature des jetons administrateur |
| `ADMIN_EMAIL`, `ADMIN_PASSWORD` | compte administrateur |
| `OPERATOR_SECRET` | secret partagé de signature des callbacks opérateurs |
| `OPERATORS_URL`, `GATEWAY_PUBLIC_URL` | URL du simulateur et de l'API (callbacks) |
| `REDIS_URL` | limites de débit (XG-13) |
| `RATE_LIMIT_BACKEND` | `redis` (défaut) ou `memory` |
| `WEB_CONCURRENCY` | nombre de processus uvicorn de l'API (défaut 1) |
| `SEED_DEMO` | `1` : crée le marchand de démo au démarrage (activé dans le compose) |

## Comptes de démo

- **Administrateur** : e-mail `admin@xaalis.sn`. Mot de passe : valeur de `ADMIN_PASSWORD`
  (`admin` sans `.env`, `change-me-admin` avec le `.env` copié depuis `.env.example`).
  `POST /v1/admin/token` renvoie le JWT.
- **Marchand de démo** (environnement test, valeurs factices) :
  - clé secrète `sk_test_demo_xaalis_00000000000000000000`
  - clé publique `pk_test_demo_xaalis_00000000000000`
  - secret de signature HMAC `sig_demo_xaalis_00000000000000000000`
  - webhook déjà enregistré vers `merchant-demo`.

## Exemple rapide

```bash
KEY="Authorization: Bearer sk_test_demo_xaalis_00000000000000000000"
curl -s -X POST localhost:8000/v1/payment-intents -H "$KEY" -H "Idempotency-Key: k1" \
  -H "Content-Type: application/json" \
  -d '{"amount": 12345, "currency": "XOF", "payer_phone": "+221771234512"}'
# puis : POST /v1/payment-intents/{id}/confirm   et   GET /v1/payment-intents/{id}/stream (SSE)
```

Un script rejoue tout le scénario de la vidéo (paiement + SSE, panne de Ndiaga Cash et bascule,
remboursement partiel, webhook en dead letter puis rejoué, rapprochement avec écarts, règlement
T+1, payout) : voir [docs/demo.md](docs/demo.md).

```bash
uv run python scripts/demo.py
```

## Tests, qualité, charge

```bash
uv sync                          # dépendances (uv.lock versionné)
docker compose up -d db redis    # PostgreSQL réel requis (pas de SQLite)
uv run alembic upgrade head
uv run pytest --cov=app          # couverture >= 85 % (actuellement ~94 %)
uv run ruff check . && uv run ruff format --check .
uv run mypy app operators merchant_demo
uv run python scripts/export_openapi.py
```

- Les tests portent le numéro de règle : `test_xg05_commission_minimum`, `test_xg09_50_concurrent_refunds_only_10_accepted`…
- Propriétés Hypothesis : équilibre du ledger après une séquence aléatoire d'opérations, commission toujours dans [100 ; 5 000], aucune séquence d'événements ne sort de la machine à états.
- Preuves de concurrence : 20 requêtes avec la même `Idempotency-Key` ne créent qu'un intent ; 50 remboursements simultanés de 1 000 FCFA sur 10 000 FCFA n'en acceptent que 10.
- **Schemathesis** (CI) : `schemathesis run http://localhost:8000/openapi.json --checks not_a_server_error`.
- **Charge** : `uv run locust -f tests/load/locustfile.py --headless -u 200 -r 50 -t 2m --host http://localhost:8000` (détails et analyse dans [docs/load-test.md](docs/load-test.md)).

## Rapprochement : format du relevé

Le simulateur publie `GET /statements/{date}.csv?operator=gopay` avec les colonnes
`operator_ref,reference,amount,status` (`status` = `success` ou `failed`). Seules les lignes
`success` sont rapprochées. `POST /v1/admin/reconciliations` accepte aussi un champ optionnel
`statements` (`{"gopay": "<csv>"}`) pour rapprocher un relevé fourni directement.
Types d'écarts : `missing_in_ledger`, `missing_in_statement`, `amount_mismatch`, `duplicate`.
Export CSV : `GET /v1/admin/reconciliations/{date}/export`. Un paiement n'est réglé en T+1 que
si sa ligne est rapprochée **sans écart**.

## Webhooks : ordre et rejeu (à lire côté marchand)

L'ordre de livraison **n'est pas garanti** (une relance peut arriver après un événement plus récent)
et un même événement peut être livré **plus d'une fois** (au moins une fois). Le marchand doit donc :

1. **vérifier la signature** : en-tête `X-Xaalis-Signature: t=<timestamp>,v1=<hmac>` avec
   `hmac = HMAC-SHA256(secret_de_l_endpoint, "<t>." + corps_brut)` ; refuser si `|now - t| > 300 s` ;
2. **dédupliquer sur `event_id`** (champ `id` du corps, aussi en-tête `X-Xaalis-Event-Id`) ;
3. **ne pas se fier à l'ordre** : après réception d'un événement, relire l'état courant de
   l'objet avec `GET /v1/payment-intents/{id}` plutôt que d'appliquer l'événement aveuglément ;
4. répondre `2xx` rapidement ; toute autre réponse déclenche une relance (8 tentatives sur ~24 h
   avec backoff exponentiel et jitter, puis dead letter) ; `POST /v1/webhook-events/{id}/replay`
   renvoie un événement, même depuis la dead letter.

`merchant-demo` (`merchant_demo/main.py`) est un exemple de récepteur correct.

## Choix à connaître (ambiguïtés du sujet, justifiées en ADR)

- Clé de signature HMAC des requêtes sensibles (remboursement, payout) : un **secret de signature
  distinct** de la clé `sk_` (la clé `sk_` n'est stockée que sous forme de hash). Signature =
  `HMAC-SHA256(signing_secret, "<timestamp>." + corps_brut)`, en-têtes `X-Xaalis-Timestamp` et
  `X-Xaalis-Signature`, tolérance 300 s.
- XG-14 (4ᵉ paiement `processing` du même payeur) : `429` avec `Retry-After`, code `too_many_processing`.
- `POST /v1/admin/merchants` renvoie aussi les clés **live** (champs `live_*`), en plus des clés test.
- Le flux SSE se ferme dès l'issue du paiement (`succeeded`, `failed`, `canceled`, `expired`).
- Les comptes du grand livre de l'environnement `test` sont préfixés `test:` (étanchéité XG-12 jusque
  dans la comptabilité).

## Limites connues

- **Bonus non réalisés** : scoring de risque gRPC, OpenTelemetry/Grafana.
- Le disjoncteur est **en mémoire par processus** : avec `WEB_CONCURRENCY > 1`, chaque processus a
  son propre état (voir ADR 0006).
- Le secret de signature HMAC des requêtes est stocké en clair en base (il doit être relu pour
  vérifier la signature) ; à chiffrer avec un KMS en production.
- Le limiteur de débit **laisse passer** si Redis est indisponible (disponibilité préférée).
- Le flux SSE interroge la base toutes les 0,5 s (simple et robuste) ; `LISTEN/NOTIFY` serait plus
  économe à grande échelle.
- `POST /graphql` n'apparaît pas dans `openapi.json` (GraphQL expose son propre schéma).
- Les objectifs de charge (200 créations/s, p95 < 150 ms) dépendent de la machine : voir
  [docs/load-test.md](docs/load-test.md).
