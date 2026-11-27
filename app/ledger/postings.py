"""Constructeurs d'écritures comptables (un seul endroit pour les schémas de comptes)."""

from app.domain.fees import compute_fee
from app.ledger.accounts import acct
from app.ledger.service import EntryIn


def payment_succeeded_entries(
    operator: str, merchant_id: str, amount: int, livemode: bool = True
) -> list[EntryIn]:
    """Paiement réussi : l'opérateur nous doit `amount` ; net au marchand, commission à Xaalis.

    Cas limite : pour amount=100 la commission minimale (100) absorbe tout, le net vaut 0.
    Une écriture à 0 est interdite en base, on l'omet.
    """
    fee = compute_fee(amount)
    net = amount - fee
    entries = [EntryIn(acct(f"operator_clearing:{operator}", livemode), amount)]
    if net > 0:
        entries.append(EntryIn(acct(f"merchant_pending:{merchant_id}", livemode), -net))
    entries.append(EntryIn(acct("xaalis_revenue", livemode), -fee))
    return entries
