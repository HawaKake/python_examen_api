# ADR 0001 : file de tâches et outbox transactionnel

**Statut** : accepté

## Contexte
Le marchand doit être notifié (webhooks) quand un paiement change d'état. Si l'on envoie le
webhook avant que la transaction soit validée, un `rollback` laisse le marchand croire qu'il a été
payé alors que non (problème du « double écriture » base + file). Le sujet attend un pattern
outbox transactionnel. Il faut aussi des tâches de fond : expiration à 15 minutes, relances de
webhooks, rapprochement et règlement nocturnes.

## Décision
- **Outbox dans PostgreSQL** : `emit_event` (`app/events.py`) écrit l'événement (`outbox_events`) et
  une livraison par endpoint abonné (`webhook_deliveries`) **dans la même transaction** que le
  changement d'état et les écritures du ledger.
- **Worker = boucle `asyncio`** (`app/worker.py`) qui interroge la base chaque seconde. Les
  livraisons sont prises avec `SELECT … FOR UPDATE SKIP LOCKED` : plusieurs workers peuvent tourner
  sans envoyer deux fois le même webhook en parallèle.
- Les travaux quotidiens (rapprochement, règlement) sont réservés par une clé primaire
  `job_runs(name, run_date)` : un seul worker les exécute, une seule fois par jour.
- Redis n'est **pas** utilisé comme file : il ne sert qu'aux limites de débit (ADR 0008).

Alternatives écartées : Celery / ARQ / Dramatiq avec Redis comme broker. Écrire en base puis
publier dans Redis recrée le problème de double écriture ; une file externe seule ne peut pas
participer à la transaction PostgreSQL.

## Conséquences
- Un webhook ne part **jamais** pour un paiement annulé : test `test_outbox_rollback_means_no_event`.
- Garantie « au moins une fois » : un événement peut être livré plusieurs fois → le marchand
  déduplique sur `event_id` (README).
- Latence de notification ≤ 1 s (intervalle de sondage) ; pas de dépendance supplémentaire.
- Le sondage consomme un peu de base au repos ; `LISTEN/NOTIFY` pourrait le réduire.
