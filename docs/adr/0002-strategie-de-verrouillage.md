# ADR 0002 : stratégie de verrouillage et niveau d'isolation

**Statut** : accepté

## Contexte
Plusieurs règles doivent tenir sous concurrence : 50 remboursements simultanés ne doivent jamais
dépasser le montant payé (XG-09), le solde du marchand ne doit pas être dépassé (XG-11), un payeur
ne peut avoir plus de 3 paiements `processing` (XG-14), un seul payout doit vider le solde, une
même `Idempotency-Key` ne produit qu'un effet.

## Décision
**READ COMMITTED** (défaut PostgreSQL) **+ verrous explicites**, plutôt que SERIALIZABLE avec
reprise sur `40001`.

| Besoin | Verrou |
|---|---|
| XG-09 / XG-11, payout, règlement | `SELECT … FOR UPDATE` sur la ligne `merchants`, **puis** sur l'intent (ordre constant : pas d'interblocage) |
| Transition d'état d'un intent | `FOR UPDATE` sur l'intent |
| XG-14 | `pg_advisory_xact_lock(hashtext(payer_phone))` avant de compter les `processing` |
| Idempotence | contrainte unique `(environment_id, key)` + `INSERT … ON CONFLICT DO NOTHING` ; la requête concurrente **attend** que la première soit validée |
| Callbacks en double | contrainte unique `(operator, operator_ref)` |
| Worker (webhooks, expiration) | `FOR UPDATE SKIP LOCKED` |

Les contraintes vivent aussi en base : `CHECK (amount_refunded <= amount)`, ledger équilibré par
trigger différé.

Pourquoi pas SERIALIZABLE : la confirmation d'un paiement appelle un opérateur **à l'intérieur**
de la transaction ; rejouer une transaction annulée (`40001`) rappellerait l'opérateur. Les
verrous explicites rendent l'intention lisible et testable.

## Conséquences
- Preuves : `test_xg09_50_concurrent_refunds_only_10_accepted` (exactement 10 acceptés),
  `test_20_concurrent_requests_same_idempotency_key_one_intent`,
  `test_concurrent_payouts_pay_only_once`, `test_concurrent_duplicate_callbacks_single_effect`.
- Les remboursements d'un même marchand sont sérialisés (débit limité par marchand, acceptable).
- Un callback ne verrouille pas le marchand : il ne fait qu'**ajouter** du solde `pending`, ce qui ne
  peut pas invalider un contrôle de solde en cours.
- Tout nouveau code qui touche aux soldes doit respecter l'ordre marchand → intent.
