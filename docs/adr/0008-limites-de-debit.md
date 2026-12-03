# ADR 0008 : limites de débit avec Redis

**Statut** : accepté

## Contexte
XG-13 : 100 requêtes par minute par clé, 20 créations d'intent par minute par numéro de payeur ;
dépassement = `429` avec `Retry-After` (OWASP API4).

## Décision
- **Fenêtre fixe d'une minute**, compteurs Redis `INCR` + `EXPIRE` dans un pipeline (atomique,
  partagé entre processus). `Retry-After` = secondes restantes dans la fenêtre.
- Limite par clé appliquée dans la dépendance d'authentification ; limite par payeur appliquée au
  moment de l'effet, donc les **rejeux idempotents ne comptent pas**.
- **Fail-open** : si Redis est indisponible, la requête passe (journalisé). Une panne du limiteur ne
  doit pas arrêter les paiements.
- `RATE_LIMIT_BACKEND=memory` pour les tests.

## Conséquences
- Une fenêtre fixe autorise jusqu'à 2× la limite à cheval sur deux minutes (rafale) ; acceptable
  ici, une fenêtre glissante serait plus précise.
- Test de charge : les limites sont par clé, donc le scénario Locust crée un marchand par
  utilisateur virtuel (docs/load-test.md).
- Autres protections API4 : corps limité à 1 Mo (413), pagination plafonnée à 100, profondeur
  GraphQL bornée à 6.
