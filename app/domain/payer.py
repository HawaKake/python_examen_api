import re

PHONE_RE = re.compile(r"^\+2217\d{8}$")  # XG-03 : +221 + 9 chiffres commençant par 7


def is_valid_phone(phone: str) -> bool:
    return PHONE_RE.fullmatch(phone) is not None


def mask_phone(phone: str) -> str:
    """+22177123 45 12 -> '+221 77 *** ** 12' (XG-03)."""
    digits = phone[4:]
    return f"+221 {digits[:2]} *** ** {digits[-2:]}"
