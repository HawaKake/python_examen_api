"""Routage par préfixe + choix du moins cher puis du meilleur taux de succès (XG-06, lot 3)."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

OPERATORS = ("gopay", "teranga", "ndiaga")
PREFIXES: dict[str, frozenset[str]] = {
    "gopay": frozenset({"77", "78"}),
    "teranga": frozenset({"76", "70"}),
    "ndiaga": frozenset({"75", "77"}),
}
# XG-06 : coût en points de base (0,9 % = 90) pour rester en entiers.
COST_BPS: dict[str, int] = {"gopay": 90, "teranga": 100, "ndiaga": 80}


def eligible_operators(phone: str) -> list[str]:
    prefix = phone[4:6]  # "+221" puis 2 chiffres
    return [op for op in OPERATORS if prefix in PREFIXES[op]]


async def success_rates(session: AsyncSession, operators: list[str]) -> dict[str, float]:
    """Taux de succès des 5 dernières minutes (1.0 si aucune donnée)."""
    rows = await session.execute(
        text(
            "SELECT operator, "
            "count(*) FILTER (WHERE status IN ('succeeded','partially_refunded','refunded')) AS ok, "
            "count(*) FILTER (WHERE status = 'failed') AS ko "
            "FROM payment_intents WHERE operator = ANY(:ops) "
            "AND updated_at > now() - interval '5 minutes' GROUP BY operator"
        ),
        {"ops": operators},
    )
    rates = {op: 1.0 for op in operators}
    for r in rows.mappings():
        total = r["ok"] + r["ko"]
        if total:
            rates[r["operator"]] = r["ok"] / total
    return rates


async def rank_operators(session: AsyncSession, phone: str) -> list[str]:
    """Éligibles triés : moins cher d'abord ; à coût égal, meilleur taux de succès."""
    candidates = eligible_operators(phone)
    if len(candidates) <= 1:
        return candidates
    rates = await success_rates(session, candidates)
    return sorted(candidates, key=lambda op: (COST_BPS[op], -rates[op], op))
