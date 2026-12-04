"""Integration fixtures: a dedicated test database built by Alembic.

The test database is ``<DB_NAME>_test`` on the PostgreSQL server from ``.env``.
It is rebuilt from scratch (downgrade base -> upgrade head) once per session,
and every test runs inside a transaction that is rolled back.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from job_engine.config.settings import load_settings

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "alembic.ini"


def alembic_config(connection) -> Config:
    cfg = Config(str(ALEMBIC_INI))
    cfg.attributes["connection"] = connection
    return cfg


def run_alembic(engine: Engine, action: str, revision: str) -> None:
    with engine.begin() as conn:
        getattr(command, action)(alembic_config(conn), revision)


@pytest.fixture(scope="session")
def test_database_url() -> URL:
    url = load_settings().database_url
    test_url = url.set(database=f"{url.database}_test")
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            exists = conn.scalar(
                text("SELECT 1 FROM pg_database WHERE datname = :name"),
                {"name": test_url.database},
            )
            if not exists:
                conn.execute(text(f'CREATE DATABASE "{test_url.database}"'))
    except OperationalError as exc:
        pytest.fail(f"PostgreSQL unavailable for integration tests: {exc.orig}")
    finally:
        admin.dispose()
    return test_url


@pytest.fixture(scope="session")
def migrated_engine(test_database_url: URL) -> Iterator[Engine]:
    engine = create_engine(test_database_url, hide_parameters=True)
    run_alembic(engine, "downgrade", "base")
    run_alembic(engine, "upgrade", "head")
    yield engine
    engine.dispose()


def truncate_all(engine: Engine) -> None:
    from job_engine.database.base import Base

    names = ", ".join(t.name for t in Base.metadata.sorted_tables)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))


@pytest.fixture
def committed_db(migrated_engine: Engine, test_database_url: URL):
    """A ``Database`` on the test DB whose sessions really commit (for services
    that manage their own transactions). Tables are emptied before and after,
    and ATS reference data is seeded."""
    from job_engine.database.connection import Database
    from job_engine.database.seed import seed_reference_data

    settings = load_settings().model_copy(update={"database_url": test_database_url})
    truncate_all(migrated_engine)
    db = Database(settings, engine=migrated_engine)
    with db.session() as session:
        seed_reference_data(session)
    yield db
    truncate_all(migrated_engine)


@pytest.fixture
def db_session(migrated_engine: Engine) -> Iterator[Session]:
    """Session whose work is always rolled back. ``session.commit()`` inside a
    test only releases a savepoint."""
    connection = migrated_engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, join_transaction_mode="create_savepoint")
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()
