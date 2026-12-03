# ADR 0005 : politique de relance des webhooks

**Statut** : accepté

## Contexte
Le sujet impose des relances avec backoff exponentiel et jitter : 8 tentatives sur environ 24 h,
puis dead letter, avec possibilité de rejouer.

## Décision
- **8 tentatives** au total. Délai avant la tentative suivante après l'échec n°`n` :
  `80 s × 3^(n−1)`, avec **jitter ±20 %** : 80 s, 4 min, 12 min, 36 min, 1 h 48, 5 h 24, 16 h 12.
  Somme ≈ 24,3 h (`test_retry_schedule_8_attempts_about_24h`).
- Succès = réponse `2xx`. Délai d'attente de 5 s, **redirections non suivies**.
- Après la 8ᵉ tentative : statut `dead` (dead letter). `POST /v1/webhook-events/{id}/replay` remet
  les livraisons de l'événement à `pending` avec 0 tentative, même depuis `dead`.
- Signature `X-Xaalis-Signature: t=<ts>,v1=<hmac>`, **secret propre à chaque endpoint**
  (`whsec_…`, affiché une seule fois), en-tête `X-Xaalis-Event-Id` unique.
- Anti-SSRF vérifié **à l'enregistrement et à chaque envoi** (rebinding DNS) pour les endpoints live.

## Conséquences
- Livraison « au moins une fois » et **sans ordre garanti** : documenté dans le README (déduplication
  sur `event_id`, relecture de l'état courant).
- Un marchand en panne plus d'un jour perd la livraison automatique mais retrouve l'événement en
  dead letter, rejouable.
- Démo : `scripts/demo.py` force `next_attempt_at` pour passer les 8 tentatives en quelques secondes.
