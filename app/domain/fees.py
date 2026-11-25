MIN_AMOUNT = 100
MAX_AMOUNT = 2_000_000
MIN_FEE = 100
MAX_FEE = 5_000


def compute_fee(amount: int) -> int:
    """Commission 1,8 % arrondie au supérieur, bornée [100 ; 5000]."""
    if not MIN_AMOUNT <= amount <= MAX_AMOUNT:
        raise ValueError("amount out of range")
    raw = (amount * 18 + 999) // 1000  # ceil(amount * 1,8 %) en entiers
    return max(MIN_FEE, min(MAX_FEE, raw))


def compute_net(amount: int) -> int:
    return amount - compute_fee(amount)
