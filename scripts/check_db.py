"""Check PostgreSQL connectivity using the application's configuration.

Usage (from the project root, venv active):
    python scripts/check_db.py

Exit codes: 0 = connected, 1 = connection/query failed, 2 = invalid configuration.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from job_engine.config.settings import ConfigurationError, load_settings  # noqa: E402
from job_engine.database.connection import (  # noqa: E402
    DatabaseConnectionError,
    check_connection,
    create_db_engine,
)
from job_engine.utils.logger import setup_logging  # noqa: E402

EXIT_OK, EXIT_DB_ERROR, EXIT_CONFIG_ERROR = 0, 1, 2


def main() -> int:
    print("[1/4] Loading configuration ...")
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"FAILED: configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIG_ERROR

    setup_logging(
        level="WARNING",  # keep console output to the messages below
        log_dir=settings.log_directory,
        file_name=settings.logging.file_name,
        max_bytes=settings.logging.max_bytes,
        backup_count=settings.logging.backup_count,
    )

    print(f"[2/4] PostgreSQL settings valid: {settings.safe_database_url}")
    engine = create_db_engine(settings)
    try:
        print("[3/4] Connecting and running 'SELECT 1' ...")
        status = check_connection(engine)
    except DatabaseConnectionError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return EXIT_DB_ERROR
    finally:
        engine.dispose()

    print(
        f"[4/4] SUCCESS: connected to database '{status.database}' "
        f"(PostgreSQL {status.server_version}) in {status.latency_ms} ms"
    )
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
