from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.pool import QueuePool

from job_engine.api.dependencies import get_db_session
from job_engine.config.settings import load_settings
from job_engine.database import Base, Database, DatabaseConnectionError, check_connection
from job_engine.database.connection import create_db_engine, describe_db_error


@pytest.fixture
def settings(clean_db_env, config_file, tmp_path):
    clean_db_env.setenv("DB_PASSWORD", "unit-secret")
    return load_settings(config_file, env_file=None, project_root=tmp_path)


def test_engine_uses_psycopg_and_pool_settings(settings):
    engine = create_db_engine(settings)
    try:
        assert engine.dialect.name == "postgresql"
        assert engine.dialect.driver == "psycopg"
        assert isinstance(engine.pool, QueuePool)
        assert engine.pool.size() == 2
        assert engine.pool._max_overflow == 1
        assert engine.pool._pre_ping is True
        assert engine.hide_parameters is True
        assert "unit-secret" not in repr(engine)
    finally:
        engine.dispose()


def test_engine_creation_does_not_connect(settings):
    # Points at a closed port; creation must still succeed (lazy connect).
    engine = create_db_engine(settings)
    assert engine.pool.checkedout() == 0
    engine.dispose()


def test_database_has_session_factory(settings):
    db = Database(settings)
    session = db.session_factory()
    try:
        assert session.bind is db.engine
    finally:
        session.close()
        db.dispose()


def test_base_metadata_naming_convention():
    assert Base.metadata.naming_convention["pk"] == "pk_%(table_name)s"


def _failing_engine(message: str) -> MagicMock:
    engine = MagicMock()
    engine.connect.side_effect = OperationalError(
        "SELECT 1", {}, Exception(message)
    )
    return engine


def test_check_connection_wraps_operational_error():
    engine = _failing_engine('connection to server at "localhost" failed: Connection refused')
    with pytest.raises(DatabaseConnectionError, match="Connection refused"):
        check_connection(engine)


def test_connection_error_message_is_redacted():
    engine = _failing_engine("bad dsn postgresql://user:hunter2@localhost/db password=hunter2")
    with pytest.raises(DatabaseConnectionError) as exc_info:
        check_connection(engine)
    assert "hunter2" not in str(exc_info.value)


def test_describe_db_error_plain_exception():
    assert describe_db_error(RuntimeError("boom\n  detail")) == "boom detail"


def test_check_connection_against_closed_port(clean_db_env, config_file):
    """Real driver, nothing listening: must fail cleanly and quickly."""
    clean_db_env.setenv("DB_HOST", "127.0.0.1")
    clean_db_env.setenv("DB_PORT", "1")
    engine = create_db_engine(load_settings(config_file, env_file=None))
    try:
        with pytest.raises(DatabaseConnectionError, match="Could not connect"):
            check_connection(engine)
    finally:
        engine.dispose()


def test_session_scope_commits_and_closes(settings):
    db = Database(settings)
    session = MagicMock()
    db.session_factory = MagicMock(return_value=session)
    with db.session() as s:
        assert s is session
    session.commit.assert_called_once()
    session.rollback.assert_not_called()
    session.close.assert_called_once()


def test_session_scope_rolls_back_on_error(settings):
    db = Database(settings)
    session = MagicMock()
    db.session_factory = MagicMock(return_value=session)
    with pytest.raises(ValueError):
        with db.session():
            raise ValueError("fail")
    session.commit.assert_not_called()
    session.rollback.assert_called_once()
    session.close.assert_called_once()


def test_fastapi_session_dependency_cleans_up(settings):
    db = Database(settings)
    session = MagicMock()
    db.session_factory = MagicMock(return_value=session)

    gen = get_db_session(db)
    assert next(gen) is session
    with pytest.raises(StopIteration):
        next(gen)
    session.close.assert_called_once()
    session.rollback.assert_not_called()

    session.reset_mock()
    gen = get_db_session(db)
    next(gen)
    with pytest.raises(RuntimeError):
        gen.throw(RuntimeError("handler failed"))
    session.rollback.assert_called_once()
    session.close.assert_called_once()
