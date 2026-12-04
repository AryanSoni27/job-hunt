from __future__ import annotations

from pathlib import Path

import pytest

DB_ENV_VARS = ("DB_HOST", "DB_PORT", "DB_NAME", "DB_USER", "DB_PASSWORD", "DATABASE_URL")

VALID_YAML = """
app:
  name: Test Engine
  version: 9.9.9
  environment: test
api:
  prefix: /api
  cors_origins: [http://localhost:5173]
database:
  pool_size: 2
  max_overflow: 1
  connect_timeout: 2
logging:
  level: debug
  directory: logs
"""


@pytest.fixture
def clean_db_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Remove DB_* variables from the process environment."""
    for name in DB_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    path = tmp_path / "settings.yaml"
    path.write_text(VALID_YAML, encoding="utf-8")
    return path
