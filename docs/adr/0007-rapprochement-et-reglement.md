# ADR 0007 : rapprochement (Polars) et règlement T+1

**Statut** : accepté

## Contexte
Chaque nuit, l'opérateur publie un relevé CSV avec des anomalies. Il faut classer les écarts et ne
régler le marchand en T+1 que pour les lignes rapprochées **sans écart**.

## Décision
- **Polars** plutôt que pandas : colonnes typées strictement (montants `Int64`, jamais de `float`
  silencieux), jointure externe explicite (`how="full"`), dépendance plus légère. La comparaison
  (`reconciliation/compare.py`) est une **fonction pure**, testée sans base.
- Les lignes `success` du relevé sont comparées aux paiements réussis du jour (`succeeded_at` dans
  la journée **Africa/Dakar**, XG-15 ; stockage en UTC). Écarts : `missing_in_ledger`,
  `missing_in_statement`, `amount_mismatch`, `duplicate`. Une ligne dupliquée n'est jamais « rapprochée ».
- Les paiements rapprochés sans écart reçoivent `reconciled_at`. Le **règlement** (`run_settlement`)
  traite ceux dont `succeeded_at` précède le jour demandé (J < J+1), non encore réglés
  (`settled_at`), ce qui le rend idempotent. Montant réglé = `min(net − remboursé, pending réel)` :
  le ledger ne peut jamais devenir négatif.
- Le worker exécute chaque nuit (≥ 01h00, heure de Dakar = UTC+0) rapprochement de la veille puis
  règlement, une fois par jour (`job_runs`). `POST /v1/admin/reconciliations` et
  `POST /v1/admin/settlements` permettent de les déclencher (JWT admin).
- Un callback tardif (XG-07) crée une ligne `reconciliation_alerts` affichée dans le rapport.

## Conséquences
- Le rapport est reproductible : relancer un jour remplace ses écarts.
- Format de relevé choisi : `operator_ref,reference,amount,status` (le sujet ne l'impose pas) ;
  un relevé fourni dans la requête permet de tester des relevés piégés externes.
- Échantillon réel : `docs/reconciliation-sample/`.
