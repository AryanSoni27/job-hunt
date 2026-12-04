"""Alembic environment.

The database URL comes from the application's settings (config/settings.yaml +
.env), never from alembic.ini, so credentials stay out of version control.
"""

from __future__ import annotations

import logging
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import create_engine, pool

# Make the job_engine package importable regardless of the working directory.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from job_engine.config.settings import get_settings  # noqa: E402
from job_engine.database.base import Base  # noqa: E402
import job_engine.models  # noqa: E402,F401  (registers every table on Base.metadata)

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

logger = logging.getLogger("alembic.env")

settings = get_settings()
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Emit SQL to stdout without a live connection."""
    context.configure(
        url=settings.database_url.render_as_string(hide_password=False),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run_with(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against the configured PostgreSQL database.

    Callers (e.g. tests) may pass an open connection via
    ``config.attributes["connection"]`` to target another database.
    """
    injected = config.attributes.get("connection")
    if injected is not None:
        _run_with(injected)
        return

    logger.info("Running migrations against %s", settings.safe_database_url)
    connectable = create_engine(
        settings.database_url,
        poolclass=pool.NullPool,
        hide_parameters=True,
        connect_args={"connect_timeout": settings.database.connect_timeout},
    )
    with connectable.connect() as connection:
        _run_with(connection)
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
