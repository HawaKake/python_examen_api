# Test de charge

**Objectif du sujet** : 200 créations d'intent/s pendant 2 minutes, p95 < 150 ms, 0 erreur hors 429.

## Lancer le test

```powershell
docker compose up --build -d
$env:ADMIN_PASSWORD = "admin"   # valeur de ADMIN_PASSWORD du compose (sans fichier .env)
uv run locust -f tests/load/locustfile.py --headless -u 200 -r 50 -t 2m --host http://localhost:8000 --csv docs/load-test-results
```

Pour utiliser plusieurs processus API (PowerShell) :

```powershell
docker compose down
$env:WEB_CONCURRENCY = "4"
docker compose up --build -d
```

Le compose transmet `WEB_CONCURRENCY` à l'API (un processus uvicorn par valeur).

## Choix du scénario

- Chaque utilisateur virtuel crée **son propre marchand** : la limite XG-13 est de 100 requêtes/min
  **par clé** ; avec une seule clé, 200 req/s déclencheraient forcément des 429.
- Chaque requête vise un **numéro de payeur différent** (limite XG-13 : 20 créations/min/payeur).
- Les 429 sont comptés comme « limite voulue », pas comme erreur.
- Boucle fermée : 200 utilisateurs attendent chacun leur réponse avant la requête suivante. La
  latence observée est donc `utilisateurs / débit` (loi de Little) : un système saturé se traduit
  par des latences élevées, pas par un débit supérieur.

## Résultats

### Essai 1 : 1 processus API (`WEB_CONCURRENCY=1`), Docker Desktop sous Windows

200 utilisateurs, montée de 50/s, 2 minutes, API + PostgreSQL + Redis + simulateur + worker en
conteneurs sur la même machine que Locust (8 threads logiques). Résultats Locust pour
`POST /v1/payment-intents` :

| Mesure | Valeur |
|---|---|
| Requêtes | 6 567 |
| Débit moyen sur la durée du test | 58 req/s (pics de 85 à 90 req/s) |
| Médiane (p50) | 1 800 ms |
| p95 / p99 | 9 100 ms / 17 000 ms |
| Maximum | 31 793 ms |
| Erreurs | 6 (0,09 %) : 3 × HTTP 500, 3 × HTTP 0 (client coupé après délai) |

**Objectif non atteint** : 58 à 90 req/s au lieu de 200, p95 de 9,1 s au lieu de 150 ms.

### Essai 2 : 4 processus API (`WEB_CONCURRENCY=4`) — À COMPLÉTER

| Mesure | Valeur |
|---|---|
| Débit moyen | _à remplir_ |
| p50 / p95 / p99 | _à remplir_ |
| Erreurs hors 429 | _à remplir_ |

Ajoute une capture de la sortie Locust (ou du fichier `docs/load-test-results_stats.csv`).

## Analyse du goulot d'étranglement

**1. Le CPU d'un seul processus est le goulot (cause principale).** Une création d'intent coûte
environ 12 ms de temps de traitement (mesuré en séquence, sans concurrence) : authentification,
deux compteurs Redis (limites XG-13), INSERT de l'intent, INSERT de l'événement, COMMIT, plus
la validation Pydantic, la résolution des dépendances FastAPI, les logs JSON et les métriques. Le
profilage ne montre **aucun point chaud isolé** (environ 7 000 appels de fonctions par requête,
chacun peu coûteux) : le coût est réparti dans le cadre applicatif. Un processus Python asynchrone
n'utilise qu'un cœur, donc sa capacité plafonne autour de 85 à 130 req/s selon la machine. Avec
200 utilisateurs en boucle fermée, la latence converge vers `200 / 85 ≈ 2,4 s`, ce que l'on
observe (moyenne 3 s, médiane 1,8 s). Remède : plusieurs processus (`WEB_CONCURRENCY`), au plus un
par cœur disponible ; l'objectif de 200 req/s à p95 < 150 ms suppose de rester nettement sous la
saturation de chaque processus, donc au moins 3 à 4 processus.

**2. Les 6 erreurs sont très probablement de la saturation, pas un défaut de logique.** Le maximum
de 31,8 s est cohérent avec le délai d'attente du pool de connexions SQLAlchemy (30 s par défaut) :
sous surcharge, des requêtes attendent une connexion libre. (Déduction à confirmer dans les logs :
`docker compose logs api | Select-String "QueuePool|TimeoutError"`.) Corrections apportées : le délai du pool
passe à 10 s et, quand il expire, l'API répond **503 `service_overloaded` avec `Retry-After`**
(délestage propre) au lieu d'une 500 (`test_pool_exhaustion_returns_503_not_500`).

**3. Taille du pool.** Chaque processus ouvre au plus `8 + 8 = 16` connexions
(`DB_POOL_SIZE`, `DB_MAX_OVERFLOW`) : 4 processus API + le worker = 80 connexions, sous le
`max_connections` de PostgreSQL (porté à 200 dans le compose). Un pool trop grand multiplié par
le nombre de processus dépasserait la limite de la base.

**4. Pistes non retenues.**
- Désactiver le `COMMIT` synchrone (`synchronous_commit=off`) : gain de latence, mais perte possible
  de transactions récentes en cas de panne ; inacceptable pour de l'argent.
- Regrouper les deux compteurs Redis dans un script Lua : un aller-retour en moins par requête,
  gain modeste devant le coût CPU du cadre applicatif.
- Générateur de charge sur la même machine : Locust consomme lui aussi du CPU et fausse légèrement
  la mesure ; un test fiable utiliserait une machine séparée.

À mesurer avant d'optimiser davantage : `docker stats` pendant le test et `GET /metrics`
(`xaalis_http_request_duration_seconds`).
