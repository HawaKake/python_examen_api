# ADR 0009 : SQL explicite plutôt qu'ORM

**Statut** : accepté

## Contexte
SQLAlchemy 2 async est imposé. Le cœur du projet (ledger, verrous, idempotence, `SKIP LOCKED`,
déclencheurs) est fait de requêtes précises dont l'ordre et les verrous comptent.

## Décision
Utiliser SQLAlchemy **Core avec `text()`** (requêtes paramétrées) et `AsyncSession` pour la
transaction, sans modèles ORM. Le schéma est défini uniquement par les migrations Alembic.

## Conséquences
- Les verrous (`FOR UPDATE`, advisory locks) et les agrégats sont visibles dans le code : plus facile
  à justifier et à auditer qu'un chargement implicite d'objets.
- Pas d'injection SQL : tous les paramètres sont liés ; aucune concaténation de données utilisateur.
- Moins de vérification de types sur les colonnes (mitigé par Pydantic en entrée/sortie et `mypy --strict`).
- GraphQL : un petit gestionnaire `Db` sérialise les accès à la session (une `AsyncSession` n'accepte
  pas deux requêtes simultanées) et les DataLoader groupent les lectures (pas de N+1).
