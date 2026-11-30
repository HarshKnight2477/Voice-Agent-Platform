"""Write the API's OpenAPI spec to web/openapi.json (input for the typed web client)."""

import json
from pathlib import Path

from voice_platform.api.main import create_app

out = Path(__file__).resolve().parent.parent / "web" / "openapi.json"
out.write_text(json.dumps(create_app().openapi(), indent=1), encoding="utf-8")
print(f"wrote {out}")
