"""Clés d'API (hash + pepper), JWT admin, signature HMAC des requêtes sensibles."""

import hashlib
import hmac
import secrets
import time

import jwt

from app.config import settings

SIGNATURE_TOLERANCE_SECONDS = 300


def generate_secret_key(livemode: bool) -> str:
    return f"sk_{'live' if livemode else 'test'}_{secrets.token_urlsafe(32)}"


def generate_public_key(livemode: bool) -> str:
    return f"pk_{'live' if livemode else 'test'}_{secrets.token_urlsafe(18)}"


def generate_signing_secret() -> str:
    return f"sig_{secrets.token_urlsafe(32)}"


def hash_key(key: str) -> str:
    """HMAC-SHA256(pepper, clé). Les clés sont aléatoires (256 bits) : un hash rapide suffit
    (Argon2id protège des mots de passe faibles, pas des clés à haute entropie). Voir ADR."""
    return hmac.new(settings.key_pepper.encode(), key.encode(), hashlib.sha256).hexdigest()


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def create_admin_token(subject: str) -> str:
    now = int(time.time())
    return jwt.encode(
        {"sub": subject, "role": "admin", "iat": now, "exp": now + settings.jwt_ttl_seconds},
        settings.jwt_secret,
        algorithm="HS256",
    )


def decode_admin_token(token: str) -> dict[str, object] | None:
    try:
        claims: dict[str, object] = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        return None
    return claims if claims.get("role") == "admin" else None


def compute_signature(signing_secret: str, timestamp: str, body: bytes) -> str:
    msg = timestamp.encode() + b"." + body
    return hmac.new(signing_secret.encode(), msg, hashlib.sha256).hexdigest()


def verify_signature(
    signing_secret: str, timestamp: str, signature: str, body: bytes, now: float | None = None
) -> bool:
    try:
        ts = int(timestamp)
    except ValueError:
        return False
    current = time.time() if now is None else now
    if abs(current - ts) > SIGNATURE_TOLERANCE_SECONDS:
        return False
    return constant_time_equal(compute_signature(signing_secret, timestamp, body), signature)
