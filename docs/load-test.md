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

**Objectif non atteint** : 58 à 90 req/s au lieu de 200, p95 de 9,1 s au lieu de 150 ms, 6 erreurs.

### Essai 2 : 4 processus API (`WEB_CONCURRENCY=4`), même machine, même scénario

Résultats Locust pour `POST /v1/payment-intents` (200 utilisateurs, 2 minutes) :

| Mesure | Essai 1 (1 processus) | Essai 2 (4 processus) | Évolution |
|---|---|---|---|
| Requêtes | 6 567 | 20 345 | × 3,1 |
| Débit moyen | 58 req/s | **171 req/s** | × 2,9 |
| Médiane (p50) | 1 800 ms | 220 ms | ÷ 8 |
| p95 | 9 100 ms | **1 800 ms** | ÷ 5 |
| p99 | 17 000 ms | 3 400 ms | ÷ 5 |
| Maximum | 31 793 ms | 6 451 ms | ÷ 5 |
| **Erreurs hors 429** | 6 (0,09 %) | **0 (0,00 %)** | éliminées |

### Bilan par rapport à l'objectif du sujet

| Objectif | Résultat | Atteint ? |
|---|---|---|
| 0 erreur hors 429 | 0 erreur sur 20 345 requêtes | **Oui** |
| 200 créations/s | 171 req/s en moyenne (86 %) | Non, proche |
| p95 < 150 ms | p95 = 1 800 ms (médiane 220 ms) | Non |

Le passage à 4 processus a presque triplé le débit et supprimé toutes les erreurs ; la latence de
queue reste élevée (p95 de 1,8 s alors que la médiane est de 220 ms).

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
saturation de chaque processus, donc au moins 3 à 4 processus. **L'essai 2 le confirme** : avec
4 processus le débit est multiplié par 2,9 et les erreurs disparaissent.

**1 bis. Pourquoi l'objectif n'est pas atteint même avec 4 processus** (hypothèses, à confirmer avec
`docker stats` pendant le test) :
- Le scénario Locust limite chaque utilisateur à 1 requête/s (`constant_pacing(1)`) : avec 200
  utilisateurs le **maximum théorique est 200 req/s**, moins la montée en charge et la phase de
  création des 200 marchands au début. 171 req/s représente donc environ 86 % du plafond du
  générateur ; mesurer au-delà de 200 req/s demanderait plus d'utilisateurs.
- Tout partage les **8 threads logiques** de la machine : 4 processus API, PostgreSQL, Redis, le
  worker, le simulateur, Locust (qui consomme un cœur) et la machine virtuelle de Docker Desktop.
  Ajouter des processus au-delà du nombre de cœurs libres n'apporte plus rien.
- La latence de queue (p95 de 1,8 s pour une médiane de 220 ms) est typique d'un système proche
  de la saturation : quelques requêtes attendent derrière des rafales, notamment pendant la montée
  en charge où 200 utilisateurs créent leur marchand en même temps (`setup:token` : moyenne de
  1,6 s).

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

**Suite possible** : exécuter Locust sur une autre machine, augmenter le nombre de cœurs alloués à
Docker Desktop (WSL2), et relancer avec `WEB_CONCURRENCY` égal au nombre de cœurs libres.

À mesurer avant d'optimiser davantage : `docker stats` pendant le test et `GET /metrics`
(`xaalis_http_request_duration_seconds`).
