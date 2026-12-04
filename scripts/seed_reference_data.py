"""Seed reference data (ATS providers). Idempotent: safe to run repeatedly.

Usage (from the project root, venv active):
    python scripts/seed_reference_data.py

Exit codes: 0 = success, 1 = database error, 2 = invalid configuration.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

from job_engine.config.settings import ConfigurationError, load_settings  # noqa: E402
from job_engine.database.connection import Database, describe_db_error  # noqa: E402
from job_engine.database.seed import seed_reference_data  # noqa: E402
from job_engine.utils.logger import setup_logging  # noqa: E402


def main() -> int:
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"FAILED: configuration error: {exc}", file=sys.stderr)
        return 2

    setup_logging(
        level=settings.logging.level,
        log_dir=settings.log_directory,
        file_name=settings.logging.file_name,
    )
    db = Database(settings)
    try:
        with db.session() as session:  # one transaction: all or nothing
            results = seed_reference_data(session)
    except SQLAlchemyError as exc:
        print(f"FAILED: {describe_db_error(exc)}", file=sys.stderr)
        print("Hint: run migrations first (alembic upgrade head).", file=sys.stderr)
        return 1
    finally:
        db.dispose()

    for table, result in results.items():
        print(f"SUCCESS: {table}: {result.inserted} inserted, {result.total} total")
    return 0


if __name__ == "__main__":
    sys.exit(main())
