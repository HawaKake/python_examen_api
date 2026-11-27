"""Noms de comptes du grand livre. XG-12 : test et live sont étanches jusque dans la comptabilité :
tous les comptes de l'environnement test sont préfixés par `test:`."""


def acct(name: str, livemode: bool) -> str:
    return name if livemode else f"test:{name}"
