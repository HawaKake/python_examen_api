"""Exporte le schéma OpenAPI dans openapi.json (à lancer avant de poser le tag).

uv run python scripts/export_openapi.py
"""

import json
from pathlib import Path

from app.main import app

Path("openapi.json").write_text(json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n")
print("openapi.json written")
