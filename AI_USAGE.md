# Usage des assistants IA

> **BROUILLON À RELIRE ET À RÉÉCRIRE PAR L'ÉTUDIANTE.** Le sujet exige que cette déclaration soit
> honnête et personnelle. Les faits ci-dessous sont réels (ils proviennent de l'historique de
> travail), mais tu dois les vérifier, les reformuler avec tes mots et compléter les sections
> marquées « À COMPLÉTER ». Un usage non déclaré découvert en soutenance est traité comme un
> plagiat ; ce qui compte à la soutenance est ta capacité à expliquer et modifier ton code.

## Outils utilisés

- **Claude (Anthropic)**, via l'interface de chat : génération du code des modules, des tests, du
  Dockerfile / compose / CI, et d'une première version de la documentation ; aide au débogage à
  partir des erreurs que j'ai collées.
- **À COMPLÉTER** : tout autre outil (Copilot, ChatGPT…), sinon écrire « aucun autre ».

## Parties concernées

| Partie | Rôle de l'IA | Mon travail |
|---|---|---|
| Squelette (uv, Docker, Alembic, CI) | code généré | **À COMPLÉTER** (exécution, erreurs corrigées, adaptation à Windows) |
| Ledger (migration, triggers, service) | code généré | **À COMPLÉTER** |
| Marchands, clés, intents, machine à états, idempotence | code généré | **À COMPLÉTER** |
| Opérateurs simulés, routage, disjoncteur, callbacks | code généré | **À COMPLÉTER** |
| Remboursements, outbox, webhooks, rapprochement, règlement | code généré | **À COMPLÉTER** |
| SSE, GraphQL, limites de débit, métriques | code généré | **À COMPLÉTER** |
| Documentation (README, ADR) | rédaction assistée | **À COMPLÉTER** (relecture, ajustements) |

## Propositions de l'IA corrigées ou rejetées

Chacun de ces cas est un défaut réel du code proposé par l'IA, découvert en exécutant les tests ou
les outils, puis corrigé.

1. **Cas limite de la commission (paiement de 100 FCFA).** Le test de propriétés Hypothesis a
   trouvé qu'un paiement de 100 FCFA donne une commission minimale de 100 et donc un net marchand
   de 0 ; l'écriture comptable à 0 est interdite par la base et faisait échouer le ledger. Le code
   proposé ne gérait pas ce cas. Correction : `ledger/postings.py` omet l'écriture à 0.
2. **Comptes du ledger partagés entre `test` et `live` (XG-12).** La première version utilisait les
   mêmes comptes pour les deux environnements : un solde `live` affichait l'argent `test`. Un test
   d'isolation l'a révélé ; correction : préfixe `test:` sur tous les comptes de test.
3. **Secret de signature des callbacks incohérent.** Le simulateur lisait `OPERATOR_SECRET` dans les
   variables système alors que la passerelle le lisait dans `.env` : toutes les signatures étaient
   refusées (401) sur ma machine, 6 tests échouaient. Correction : les deux lisent la même
   configuration.
4. **`alembic.ini` sans `prepend_sys_path`.** Les migrations échouaient avec `No module named 'app'`
   donc les tables n'existaient pas. Correction : ajout de `prepend_sys_path = .`.
5. **Erreurs 500 trouvées par Schemathesis.** Un caractère NUL (`\u0000`) dans un texte et une URL
   de webhook mal formée (`http://[abc`) provoquaient des erreurs 500. Correction : refus en 422
   (`schemas_base.py`, `webhooks/ssrf.py`).
6. **À COMPLÉTER (optionnel mais conseillé)** : un cas où *j'ai* choisi de ne pas suivre l'IA ou de
   modifier sa proposition, avec la raison.

## Ce que je comprends et sais expliquer en soutenance

**À COMPLÉTER avec tes mots**, par exemple : pourquoi les montants sont des entiers et pourquoi
débit positif / crédit négatif ; pourquoi l'équilibre du ledger est vérifié à la fois en Python et
par un trigger ; comment l'idempotence évite un double effet sous concurrence ; pourquoi
l'événement d'outbox est écrit dans la même transaction ; comment la bascule évite un double débit ;
comment passer la commission minimale de 100 à 150 FCFA et quel test change (`app/domain/fees.py`,
`tests/test_fees.py`).
