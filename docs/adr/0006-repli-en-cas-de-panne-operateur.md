# ADR 0006 : repli en cas de panne d'un opérateur (et du scoring)

**Statut** : accepté (volet opérateur) ; volet scoring : politique proposée, non implémentée

## Contexte
Les opérateurs sont peu fiables (latence, 503, callbacks en double). Il faut un disjoncteur, une
bascule vers un autre opérateur éligible, et **ne jamais débiter deux fois le payeur**.

## Décision
- **Disjoncteur par opérateur** (`operators_client/breaker.py`) : fermé → ouvert après **5 échecs
  consécutifs** → semi-ouvert après **30 s** (une seule requête d'essai à la fois) → fermé au
  premier succès. Horloge injectable pour les tests.
- **Appel sortant** : timeout 3 s (connexion 1 s), **2 essais tenacity** sur le même opérateur. Les
  retries sont sans danger car chaque appel porte `reference = id de l'intent` et l'opérateur
  déduplique.
- **Bascule seulement si rien n'a été accepté** : 503, connexion refusée, disjoncteur ouvert.
- **Timeout de lecture = ambigu** (l'opérateur a peut-être débité) : **pas de bascule** ; l'intent
  passe `processing` et se résout par callback ou par expiration + rapprochement. C'est ce qui
  garantit l'absence de double débit.
- Si **aucun** opérateur n'accepte : `503 operator_unavailable` + `Retry-After`, l'intent reste
  `created` (rien n'a été débité, le marchand peut réessayer).
- Un callback venant d'un autre opérateur que celui du routage est ignoré et déclenche une alerte.

## Conséquences
- Le disjoncteur est **en mémoire par processus** : avec plusieurs processus API, chacun a son état ;
  le partager (Redis) serait une évolution.
- Le choix « pas de bascule sur ambiguïté » peut laisser un paiement `processing` jusqu'à 15 min,
  mais protège le payeur.
- **Scoring de risque (bonus gRPC)** : non réalisé. Politique envisagée, à justifier si
  implémenté : appel avec deadline de 150 ms ; en cas d'indisponibilité, *fail-open* sous un seuil
  de montant (la disponibilité du paiement prime) avec journalisation, *fail-closed* au-dessus.
