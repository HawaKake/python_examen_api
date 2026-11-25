import pytest

from app.domain.payer import is_valid_phone, mask_phone


def test_xg03_mask() -> None:
    assert mask_phone("+221771234512") == "+221 77 *** ** 12"


@pytest.mark.parametrize("p", ["+221771234512", "+221701234567"])
def test_xg03_valid(p: str) -> None:
    assert is_valid_phone(p)


@pytest.mark.parametrize("p", ["+22177123451", "+2216 71234567", "771234512", "+221871234512"])
def test_xg03_invalid(p: str) -> None:
    assert not is_valid_phone(p)
