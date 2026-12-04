# Test de charge

**Objectif du sujet** : 200 créations d'intent/s pendant 2 minutes, p95 < 150 ms, 0 erreur hors 429.

## Lancer le test

```powershell
docker compose up --build -d
$env:ADMIN_PASSWORD = "admin"   # valeur de ADMIN_PASSWORD du compose
uv run locust -f tests/load/locustfile.py --headless -u 200 -r 50 -t 2m --host http://localhost:8000 --csv docs/load-test-results
```

Pour utiliser plusieurs processus API : `$env:WEB_CONCURRENCY = "4"` puis `docker compose up --build -d` (PowerShell ; la variable est transmise à l'API par le compose).

## Choix du scénario

- Chaque utilisateur virtuel crée **son propre marchand** : la limite XG-13 est de 100 requêtes/min
  **par clé** ; avec une seule clé, 200 req/s déclencheraient forcément des 429.
- Chaque requête vise un **numéro de payeur différent** (limite XG-13 : 20 créations/min/payeur).
- Les 429 sont comptés comme « limite voulue », pas comme erreur.

## Résultats

### Mesure préliminaire (environnement de développement de l'assistant, 1 CPU partagé)

| Mesure | Valeur |
|---|---|
| Machine | 1 vCPU partagé entre Locust, API (1 worker), PostgreSQL et Redis |
| Utilisateurs | 150, 25 s |
| Débit | 143 créations/s |
| Erreurs | 0 |
| p50 / p95 | 82 ms / 720 ms |

Cette machine est saturée par le générateur de charge lui-même : ces chiffres ne servent pas de
résultat final.

### Mesure finale (À COMPLÉTER sur ta machine, 2 minutes, 200 utilisateurs)

| Mesure | Valeur |
|---|---|
| Machine (CPU / RAM) | _à remplir_ |
| `WEB_CONCURRENCY` | _à remplir_ |
| Débit moyen | _à remplir_ |
| p95 | _à remplir_ |
| Erreurs hors 429 | _à remplir_ |

Colle ici une capture de la sortie Locust (ou du fichier `docs/load-test-results_stats.csv`).

## Analyse du goulot d'étranglement

Une création d'intent coûte environ 5 allers-retours : lecture de la clé (authentification),
2 compteurs Redis (limite par clé, limite par payeur), INSERT de l'intent, INSERT de l'événement,
puis COMMIT. Pistes, par ordre de probabilité :

1. **CPU d'un seul processus uvicorn** : l'API est asynchrone mais Python n'utilise qu'un cœur.
   Remède : `WEB_CONCURRENCY=4` (un processus par cœur). Le disjoncteur étant en mémoire, chaque
   processus a le sien (voir ADR sur le repli).
2. **Latence PostgreSQL sur le COMMIT** (fsync). Remède possible : `synchronous_commit=off` en test
   (non recommandé en production pour de l'argent).
3. **Pool de connexions** : `pool_size=20` + `max_overflow=20` par processus. Si `pg_stat_activity`
   montre des requêtes en attente, augmenter le pool sans dépasser `max_connections` de PostgreSQL.
4. **Redis** : 2 allers-retours par requête ; un script Lua les regrouperait en un seul.

À mesurer avant d'optimiser : `docker stats` pendant le test, et `GET /metrics`
(`xaalis_http_request_duration_seconds`).
