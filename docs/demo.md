# Démonstration vidéo (5 minutes maximum)

Le sujet impose ce scénario, dans cet ordre : paiement réussi suivi en SSE, panne de Ndiaga Cash et
bascule, remboursement partiel, webhook en dead letter puis rejoué, rapprochement avec écarts,
règlement T+1.

## Préparation (avant d'enregistrer)

```powershell
docker compose down -v          # repartir d'une base vide
docker compose up --build       # laisser ce terminal visible
```

Attendre que les logs affichent `Uvicorn running` pour `api`, `operators` et `merchant-demo`, puis
dans un **second terminal**, à la racine du projet :

```powershell
uv sync
uv run python scripts/demo.py
```

Le script dure environ **40 secondes** et affiche chaque étape avec son titre. Il utilise les clés
du marchand de démo et pilote le simulateur via `POST /_chaos`.

## Plan conseillé (≈ 4 min 30)

| Temps | Montrer | À dire |
|---|---|---|
| 0:00 | `ARCHITECTURE.md` (schéma) | Les 6 services, le ledger au centre, l'outbox |
| 0:30 | terminal `docker compose up` | Tout démarre en une commande (migrations + données de démo) |
| 0:50 | lancer `scripts/demo.py`, étape 1 | Paiement créé, confirmé ; les événements SSE `snapshot → processing → succeeded` s'affichent en direct |
| 1:30 | étape 2 | Ndiaga Cash en panne : bascule vers Go Pay, **un seul débit** ; le disjoncteur passe à `2.0` (ouvert) après 5 échecs |
| 2:10 | étape 3 | Remboursement partiel signé HMAC : `partially_refunded`, commission non remboursée |
| 2:40 | étape 4 | Le marchand en panne : 8 tentatives puis **dead letter** ; le `replay` livre l'événement |
| 3:20 | étape 5 | Rapprochement : les 4 types d'écarts (`missing_in_ledger`, `missing_in_statement`, `amount_mismatch`, `duplicate`) |
| 3:50 | étape 6 | Règlement T+1 : seules les lignes rapprochées passent de `pending` à `available` ; payout ; ledger toujours équilibré |
| 4:20 | navigateur : `http://localhost:8000/docs`, `/metrics` | Contrat OpenAPI, métriques Prometheus |

## Conseils

- Enregistrement d'écran sous Windows : `Win + G` (Xbox Game Bar) ou OBS Studio.
- Agrandir la police du terminal (`Ctrl` + molette) pour que ce soit lisible en vidéo.
- Ne pas improviser : lancer le script **une fois à blanc** avant d'enregistrer.
- Si une étape échoue (ex. un paiement simulé refusé à 5 %, aléa normal de Go Pay), relancer
  `uv run python scripts/demo.py` : le script remet le simulateur à zéro au début.
- Publier en YouTube « non répertorié » ou Google Drive, puis coller le lien dans `README.md`.
