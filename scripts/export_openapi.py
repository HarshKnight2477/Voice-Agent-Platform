"""Write the API's OpenAPI spec to web/openapi.json (input for the typed web client).

  uv run python scripts/export_openapi.py      (or, from web/: pnpm api:types)
"""

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)  # settings are read from the repository's .env

from voice_platform.api.main import create_app  # noqa: E402

out = ROOT / "web" / "openapi.json"
out.write_text(json.dumps(create_app().openapi(), indent=1), encoding="utf-8")
print(f"wrote {out}")
