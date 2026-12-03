# ADR 0003 : hachage des clés d'API et signature des requêtes

**Statut** : accepté

## Contexte
La clé secrète `sk_…` n'est affichée qu'une fois ; en base on ne stocke que son empreinte
(SHA-256 avec poivre lu dans l'environnement, ou Argon2id : à justifier). Les endpoints sensibles
exigent en plus une signature HMAC de la requête.

## Décision
- **`HMAC-SHA256(KEY_PEPPER, clé)`** (`app/security.py`). Les clés sont des secrets aléatoires de
  256 bits (`secrets.token_urlsafe(32)`) : contrairement à un mot de passe, il n'y a pas de
  dictionnaire à deviner, donc un hachage lent (Argon2id) n'apporterait presque rien, mais
  coûterait des dizaines de millisecondes **à chaque requête** (objectif : p95 < 150 ms).
  Le poivre garde les empreintes inutilisables si seule la base fuite.
- Recherche par empreinte (`api_keys.secret_hash` unique) : une seule requête indexée.
  Les comparaisons de secrets (identifiants admin, signatures HMAC) utilisent
  `hmac.compare_digest` (temps constant).
- **Rotation** : `POST /v1/api-keys/rotate` crée une nouvelle clé et pose `expires_at = now() + 24 h`
  sur les anciennes (verrou sur l'environnement).
- **Signature des requêtes sensibles** : la clé `sk_` n'étant pas relisible, la signature utilise un
  **secret de signature distinct** (`signing_secret`, affiché à la création) :
  `HMAC-SHA256(signing_secret, "<timestamp>." + corps)`, tolérance 300 s.
- Administrateur : JWT HS256 (`role=admin`, expiration 1 h).

## Conséquences
- Le `signing_secret` est stocké **en clair** (il doit être relu pour vérifier la signature) : risque
  accepté en démo ; en production on le chiffrerait avec un KMS.
- Perdre `KEY_PEPPER` invalide toutes les clés : il faut le sauvegarder comme un secret.
- L'authentification coûte une requête SQL indexée, sans hachage coûteux.
