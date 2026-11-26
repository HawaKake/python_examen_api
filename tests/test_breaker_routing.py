import pytest

from app.operators_client.breaker import BreakerState, CircuitBreaker
from app.operators_client.routing import COST_BPS, eligible_operators


@pytest.mark.parametrize(
    ("phone", "expected"),
    [
        ("+221781234567", ["gopay"]),
        ("+221761234567", ["teranga"]),
        ("+221701234567", ["teranga"]),
        ("+221751234567", ["ndiaga"]),
        ("+221771234567", ["gopay", "ndiaga"]),
    ],
)
def test_xg06_eligible_by_prefix(phone: str, expected: list[str]) -> None:
    assert eligible_operators(phone) == expected


def test_xg06_costs() -> None:
    assert COST_BPS == {"gopay": 90, "teranga": 100, "ndiaga": 80}
    assert COST_BPS["ndiaga"] < COST_BPS["gopay"]  # pour 77, ndiaga d'abord


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_breaker_opens_after_5_failures_then_half_open_after_30s() -> None:
    clock = FakeClock()
    b = CircuitBreaker(clock=clock)
    for _ in range(4):
        b.record_failure()
        assert b.state is BreakerState.CLOSED
    b.record_failure()
    assert b.state is BreakerState.OPEN and not b.allow()
    clock.now = 29.9
    assert b.state is BreakerState.OPEN
    clock.now = 30.0
    assert b.state is BreakerState.HALF_OPEN
    assert b.allow() and not b.allow()  # un seul essai à la fois
    b.record_failure()
    assert b.state is BreakerState.OPEN  # l'essai échoue : on rouvre
    clock.now = 61.0
    assert b.allow()
    b.record_success()
    assert b.state is BreakerState.CLOSED and b.allow()


def test_breaker_success_resets_consecutive_count() -> None:
    b = CircuitBreaker()
    for _ in range(4):
        b.record_failure()
    b.record_success()
    for _ in range(4):
        b.record_failure()
    assert b.state is BreakerState.CLOSED
