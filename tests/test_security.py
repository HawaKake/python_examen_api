import time

from app.security import compute_signature, verify_signature


def test_signature_roundtrip_and_tolerance() -> None:
    ts = str(int(time.time()))
    sig = compute_signature("sec", ts, b'{"a":1}')
    assert verify_signature("sec", ts, sig, b'{"a":1}')
    assert not verify_signature("sec", ts, sig, b'{"a":2}')
    assert not verify_signature("other", ts, sig, b'{"a":1}')
    old = str(int(time.time()) - 301)
    assert not verify_signature("sec", old, compute_signature("sec", old, b"x"), b"x")
