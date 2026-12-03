# Architecture

Architecture en **modules par domaine**, un seul dépôt, six processus lancés par `docker compose`.
Règle de dépendance : les modules métier ne dépendent que du **domaine pur** (`app/domain`) et du
**ledger** ; les routeurs (HTTP) dépendent des services, jamais l'inverse.

```mermaid
flowchart LR
    M[Marchand] -->|REST / GraphQL / SSE| API
    API -->|SQL| DB[(PostgreSQL 16)]
    API -->|compteurs| R[(Redis)]
    API -->|POST /operator/payments| OP[operators : simulateur]
    OP -->|callback signé| API
    W[worker] -->|SKIP LOCKED| DB
    W -->|webhook signé| MD[merchant-demo]
    W -->|GET /statements| OP
```

## Processus

| Processus | Code | Rôle |
|---|---|---|
| `api` | `app/main.py` | API publique, authentification, machine à états, ledger, idempotence |
| `worker` | `app/worker.py` | expiration à 15 min, envoi/relance des webhooks, rapprochement + règlement chaque nuit (01h00) |
| `operators` | `operators/main.py` | simulateur Go Pay / Teranga Money / Ndiaga Cash, `/_chaos`, relevés CSV piégés |
| `merchant-demo` | `merchant_demo/main.py` | récepteur de webhooks qui vérifie la signature |
| `db`, `redis` | images officielles | stockage transactionnel ; limites de débit |

## Modules (`app/`)

| Module | Responsabilité | Dépend de |
|---|---|---|
| `domain/` | règles pures sans E/S : commission (`fees`), numéro payeur (`payer`), **table de transitions** (`state_machine`) | – |
| `ledger/` | écritures en partie double (`service`), schémas de postage (`postings`), noms de comptes par environnement (`accounts`), `GET /ledger/health` | `domain` |
| `merchants/`, `auth.py`, `security.py` | marchands, clés `pk_`/`sk_` hachées, rotation, JWT admin, signature HMAC | – |
| `payments/` | intents, confirmation, annulation, expiration, callbacks opérateurs, flux SSE | `domain`, `ledger`, `operators_client`, `events`, `idempotency` |
| `operators_client/` | routage par préfixe et coût, **disjoncteur**, appels sortants (timeout, retry), bascule | `config` |
| `refunds/` | remboursements (XG-08 à XG-11) | `payments`, `ledger`, `events` |
| `payouts/` | solde, payout, règlement T+1 | `ledger`, `events` |
| `reconciliation/` | comparaison relevé/ledger avec Polars (`compare`, fonction pure), rapport, export CSV | `ledger`, `operators_client` |
| `events.py`, `webhooks/` | **outbox transactionnel**, endpoints, envoi signé, relances, dead letter, replay, protection SSRF | – |
| `graphql_api/` | schéma Strawberry en lecture seule, DataLoader | `payments` (tables) |
| `idempotency.py`, `ratelimit.py`, `errors.py`, `observability.py`, `metrics.py` | transversal : idempotence en base, limites de débit, RFC 9457, logs JSON + métriques | – |

## Flux principal d'un paiement

1. `POST /v1/payment-intents` (idempotent) → intent `created` ; événement dans `payment_events`.
2. `POST …/confirm` → verrou de l'intent, vérification XG-14, routage, appel opérateur
   (disjoncteur + bascule) → `processing`.
3. L'opérateur appelle `POST /v1/operators/{op}/callback` : signature vérifiée, déduplication,
   puis **dans une seule transaction** : transition `succeeded` + écritures du ledger + événement
   d'outbox.
4. Le worker lit l'outbox, envoie le webhook signé (relances, dead letter).
5. Chaque nuit : rapprochement de la veille puis règlement T+1 (`pending` → `available`) ; le
   marchand déclenche un payout (`available` → `payout`).

## Garanties et où elles vivent

| Garantie | Mécanisme |
|---|---|
| Ledger équilibré, immuable (XG-16) | trigger d'immutabilité + contrainte différée de somme nulle, **en base** (`migrations/0001`) ; vérifié par Hypothesis |
| Idempotence | table `idempotency_keys` (clé unique), `INSERT … ON CONFLICT` dans la **même transaction** que l'effet |
| Pas de dépassement de remboursement (XG-09) | verrou `FOR UPDATE` marchand puis intent (ordre constant) + `CHECK` en base |
| Pas de webhook pour un rollback | outbox : événement écrit dans la transaction métier |
| Pas de double débit chez l'opérateur | référence = id de l'intent (l'opérateur déduplique) ; bascule seulement si rien n'a été accepté |
| Étanchéité test / live (XG-12) | filtre `livemode` partout + 404 ; comptes du ledger préfixés `test:` |

Décisions détaillées : [docs/adr/](docs/adr/).
