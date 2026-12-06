"""Export the FastAPI OpenAPI schema to ``docs/openapi.json`` without a running DB (T8.5)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from cryptography.fernet import Fernet
from pydantic import SecretStr

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BACKEND_SRC = _REPO_ROOT / "backend" / "src"
if str(_BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(_BACKEND_SRC))

from dq.api import create_app  # noqa: E402
from dq.platform.config import Settings  # noqa: E402


def export_openapi(output_path: Path | None = None) -> Path:
    """Generate ``docs/openapi.json`` from ``create_app(use_fakes=True)``."""
    target = output_path or (_REPO_ROOT / "docs" / "openapi.json")
    dev_settings = Settings(
        metadata_db_url=SecretStr("sqlite:///:memory:"),
        secret_keys=SecretStr(Fernet.generate_key().decode("ascii")),
    )
    app = create_app(settings=dev_settings, use_fakes=True)
    schema = app.openapi()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    out = export_openapi()
    print(f"Wrote OpenAPI schema to {out}")
