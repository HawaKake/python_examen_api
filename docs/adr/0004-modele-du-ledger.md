# ADR 0004 : modèle du ledger en partie double

**Statut** : accepté

## Contexte
Tout mouvement d'argent doit être une transaction comptable d'au moins deux écritures dont la
somme est nulle ; aucun solde n'est une colonne modifiable ; les écritures sont immuables (XG-16).

## Décision
- Deux tables : `ledger_transactions` et `ledger_entries(account, amount bigint)`. Convention :
  **débit > 0, crédit < 0**. `CHECK (amount <> 0)`.
- **Immutabilité** : triggers `BEFORE UPDATE OR DELETE` qui lèvent une exception. Une erreur se
  corrige par une écriture d'extourne (nouvelle transaction), jamais par modification.
- **Équilibre** : trigger `CONSTRAINT … DEFERRABLE INITIALLY DEFERRED` qui vérifie `SUM = 0` par
  transaction **au COMMIT**, en plus du contrôle Python (`post_transaction`). Même un `INSERT` SQL
  direct déséquilibré est refusé (test dédié).
- Soldes **calculés par agrégation** (`SUM(amount)` par compte, index sur `account`) ; pas
  d'instantané matérialisé.
- Comptes : `operator_clearing:{op}`, `merchant_pending:{m}`, `merchant_available:{m}`,
  `merchant_payout:{m}`, `xaalis_revenue`.

| Événement | Écritures |
|---|---|
| Paiement réussi 10 000 | `operator_clearing` +10 000 ; `merchant_pending` −9 820 ; `xaalis_revenue` −180 |
| Règlement T+1 | `merchant_pending` +x ; `merchant_available` −x |
| Remboursement r | `merchant_available`/`merchant_pending` +r ; `operator_clearing` −r (la commission n'est **pas** rendue, XG-10) |
| Payout | `merchant_available` +v ; `merchant_payout` −v |

- **Étanchéité test/live (XG-12)** : tous les comptes de l'environnement test sont préfixés `test:`.
  Sans cela un solde `live` affichait l'argent `test` (bug trouvé par un test).
- **Cas limite** : pour un paiement de 100 FCFA la commission minimale (100) absorbe tout, le net
  vaut 0 ; une écriture à 0 est interdite, elle est omise (`ledger/postings.py`, trouvé par Hypothesis).

## Conséquences
- Invariant vérifié à trois niveaux : base (trigger), service (Python), `GET /v1/admin/ledger/health`
  et test Hypothesis après une séquence aléatoire d'opérations.
- `TRUNCATE` (réservé aux tests) contourne les triggers de ligne ; en production le rôle applicatif
  ne doit pas avoir ce droit.
- Le calcul d'un solde coûte une agrégation ; un instantané serait à prouver cohérent.
