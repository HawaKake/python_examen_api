import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.domain.fees import compute_fee, compute_net


@pytest.mark.parametrize(
    ("amount", "fee", "net"),
    [(1_000, 100, 900), (10_000, 180, 9_820), (12_345, 223, 12_122), (500_000, 5_000, 495_000)],
)
def test_xg04_commission_examples(amount: int, fee: int, net: int) -> None:
    assert compute_fee(amount) == fee
    assert compute_net(amount) == net


def test_xg05_commission_minimum() -> None:
    assert compute_fee(100) == 100


def test_xg05_commission_maximum() -> None:
    assert compute_fee(2_000_000) == 5_000


@pytest.mark.parametrize("bad", [99, 2_000_001, 0, -5])
def test_xg01_amount_out_of_range(bad: int) -> None:
    with pytest.raises(ValueError):
        compute_fee(bad)


@given(st.integers(min_value=100, max_value=2_000_000))
def test_xg05_fee_always_in_bounds(amount: int) -> None:
    assert 100 <= compute_fee(amount) <= 5_000
