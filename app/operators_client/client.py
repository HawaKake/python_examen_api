"""Appels sortants vers les opérateurs : timeout, retry, disjoncteur, bascule.

Règle d'or « jamais débiter deux fois » :
- on bascule vers un autre opérateur UNIQUEMENT si le premier n'a certainement rien accepté
  (503, connexion refusée, disjoncteur ouvert) ;
- un timeout de lecture est ambigu (l'opérateur a peut-être débité) : pas de bascule, l'intent
  reste `processing` et se résout par callback ou par expiration + rapprochement ;
- chaque appel porte `reference` = id de l'intent : l'opérateur déduplique, donc un retry sur le
  même opérateur est sans danger.
"""

import enum
from collections.abc import Callable
from dataclasses import dataclass

import httpx
from tenacity import (
    AsyncRetrying,
    retry_if_result,
    stop_after_attempt,
    wait_exponential,
)

from app.config import settings
from app.operators_client.breaker import CircuitBreaker
from app.operators_client.routing import OPERATORS


class Outcome(enum.Enum):
    ACCEPTED = "accepted"
    UNAVAILABLE = "unavailable"  # rien n'a été accepté : bascule possible
    AMBIGUOUS = "ambiguous"  # timeout : peut-être débité, pas de bascule


@dataclass(frozen=True)
class ChargeResult:
    outcome: Outcome
    operator: str
    operator_ref: str | None = None


def _default_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(3.0, connect=1.0))


class OperatorGateway:
    def __init__(
        self,
        http_factory: Callable[[], httpx.AsyncClient] = _default_http,
        breakers: dict[str, CircuitBreaker] | None = None,
    ) -> None:
        self._http_factory = http_factory
        self.breakers = breakers or {op: CircuitBreaker() for op in OPERATORS}

    async def _call_once(
        self, operator: str, reference: str, phone: str, amount: int, request_id: str | None
    ) -> ChargeResult:
        callback_url = f"{settings.gateway_public_url}/v1/operators/{operator}/callback"
        headers = {"X-Request-Id": request_id} if request_id else {}
        client = self._http_factory()
        try:
            resp = await client.post(
                f"{settings.operators_url}/{operator}/payments",
                json={
                    "reference": reference,
                    "phone": phone,
                    "amount": amount,
                    "callback_url": callback_url,
                },
                headers=headers,
            )
        except httpx.ConnectError:
            return ChargeResult(Outcome.UNAVAILABLE, operator)
        except httpx.TimeoutException:
            return ChargeResult(Outcome.AMBIGUOUS, operator)
        except httpx.HTTPError:
            return ChargeResult(Outcome.AMBIGUOUS, operator)
        finally:
            await client.aclose()
        if resp.status_code == 202:
            return ChargeResult(Outcome.ACCEPTED, operator, resp.json()["operator_ref"])
        if resp.status_code >= 500:
            return ChargeResult(Outcome.UNAVAILABLE, operator)
        return ChargeResult(Outcome.UNAVAILABLE, operator)  # 4xx : refus net, rien débité

    async def charge(
        self, operator: str, reference: str, phone: str, amount: int, request_id: str | None = None
    ) -> ChargeResult:
        """Un opérateur : disjoncteur + retry tenacity (2 essais, sûr grâce à `reference`)."""
        breaker = self.breakers[operator]

        async def attempt() -> ChargeResult:
            if not breaker.allow():
                return ChargeResult(Outcome.UNAVAILABLE, operator)
            result = await self._call_once(operator, reference, phone, amount, request_id)
            if result.outcome is Outcome.ACCEPTED:
                breaker.record_success()
            else:
                breaker.record_failure()
            return result

        retrying = AsyncRetrying(
            stop=stop_after_attempt(2),
            wait=wait_exponential(multiplier=0.05, max=0.2),
            retry=retry_if_result(lambda r: r.outcome is Outcome.UNAVAILABLE),
            retry_error_callback=lambda state: (
                state.outcome.result()
                if state.outcome
                else ChargeResult(Outcome.UNAVAILABLE, operator)
            ),
        )
        final: ChargeResult = await retrying(attempt)
        return final

    async def charge_with_failover(
        self,
        candidates: list[str],
        reference: str,
        phone: str,
        amount: int,
        request_id: str | None = None,
    ) -> ChargeResult | None:
        """Essaie les opérateurs dans l'ordre. None si aucun n'a rien accepté."""
        for operator in candidates:
            result = await self.charge(operator, reference, phone, amount, request_id)
            if result.outcome in (Outcome.ACCEPTED, Outcome.AMBIGUOUS):
                return result
        return None


gateway = OperatorGateway()


def get_gateway() -> OperatorGateway:
    return gateway
