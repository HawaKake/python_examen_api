"""Base des modèles d'entrée : champs inconnus interdits (API3) et caractère NUL refusé.

Le NUL (\\u0000) est valide en JSON mais PostgreSQL ne peut pas le stocker dans un texte : sans ce
garde-fou il provoque une erreur 500 (trouvé par Schemathesis).
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, model_validator


def contains_nul(value: Any) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(contains_nul(k) or contains_nul(v) for k, v in value.items())
    if isinstance(value, list | tuple):
        return any(contains_nul(v) for v in value)
    return False


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def reject_nul(cls, data: Any) -> Any:
        if contains_nul(data):
            raise ValueError("NUL characters are not allowed")
        return data
