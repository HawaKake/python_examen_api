"""Constructeurs d'écritures comptables (un seul endroit pour les schémas de comptes)."""

from app.domain.fees import compute_fee
from app.ledger.service import EntryIn


def payment_succeeded_entries(operator: str, merchant_id: str, amount: int) -> list[EntryIn]:
    """Paiement réussi : l'opérateur nous doit `amount` ; net au marchand, commission à Xaalis.

    Cas limite : pour amount=100 la commission minimale (100) absorbe tout, le net vaut 0.
    Une écriture à 0 est interdite en base, on l'omet.
    """
    fee = compute_fee(amount)
    net = amount - fee
    entries = [EntryIn(f"operator_clearing:{operator}", amount)]
    if net > 0:
        entries.append(EntryIn(f"merchant_pending:{merchant_id}", -net))
    entries.append(EntryIn("xaalis_revenue", -fee))
    return entries
