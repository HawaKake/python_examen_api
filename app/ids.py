from ulid import ULID


def new_id(prefix: str) -> str:
    """Identifiant préfixé et triable dans le temps (ULID)."""
    return f"{prefix}_{ULID()}"
