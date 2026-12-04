"""Integration tests against the configured local PostgreSQL (.env).

These FAIL (not skip) when PostgreSQL is unreachable, so a green run always
means a real database was used.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.engine import URL

from job_engine.config.settings import Settings, load_settings
from job_engine.database import Database, DatabaseConnectionError, check_connection
from job_engine.database.connection import create_db_engine
from job_engine.main import create_app

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def settings() -> Settings:
    return load_settings()


@pytest.fixture(scope="module")
def database(settings: Settings):
    db = Database(settings)
    try:
        db.check_connection()
    except DatabaseConnectionError as exc:
        db.dispose()
        pytest.fail(f"PostgreSQL unavailable at {settings.safe_database_url}: {exc}")
    yield db
    db.dispose()


def test_connection_and_simple_query(database: Database, settings: Settings):
    status = database.check_connection()
    assert status.database == settings.database_url.database
    assert status.server_version
    assert status.latency_ms >= 0


def test_session_executes_query(database: Database):
    with database.session() as session:
        assert session.execute(text("SELECT 1 + 1")).scalar_one() == 2


def test_session_rolls_back_on_error(database: Database):
    with pytest.raises(ZeroDivisionError):
        with database.session() as session:
            session.execute(text("CREATE TEMP TABLE m1_rollback_probe (id int)"))
            raise ZeroDivisionError
    with database.session() as session:
        exists = session.execute(text("SELECT to_regclass('m1_rollback_probe')")).scalar()
    assert exists is None


def test_pool_reuses_connections(database: Database):
    for _ in range(3):
        database.check_connection()
    assert database.engine.pool.checkedout() == 0


def test_db_health_endpoint(settings: Settings, database: Database):
    with TestClient(create_app(settings)) as client:
        response = client.get("/api/health/db")
    assert response.status_code == 200
    assert response.json()["database"] == "connected"


def test_wrong_password_is_reported_cleanly(settings: Settings, database: Database):
    url: URL = settings.database_url.set(password="definitely-wrong-password")
    bad = settings.model_copy(update={"database_url": url})
    engine = create_db_engine(bad)
    try:
        with pytest.raises(DatabaseConnectionError) as exc_info:
            check_connection(engine)
    finally:
        engine.dispose()
    assert "definitely-wrong-password" not in str(exc_info.value)
    assert "authentication failed" in str(exc_info.value).lower()


def test_alembic_version_table_present(database: Database):
    """Run `alembic upgrade head` first; it creates alembic_version."""
    with database.session() as session:
        version = session.execute(text("SELECT version_num FROM alembic_version")).scalar()
    assert version
