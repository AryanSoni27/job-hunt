"""PostgreSQL engine, connection pool, sessions and health checks."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from job_engine.config.settings import Settings
from job_engine.utils.logger import redact

logger = logging.getLogger(__name__)


class DatabaseConnectionError(RuntimeError):
    """Raised when PostgreSQL cannot be reached or queried."""


@dataclass(frozen=True)
class DatabaseStatus:
    database: str
    server_version: str
    latency_ms: float


def create_db_engine(settings: Settings) -> Engine:
    """Create a pooled psycopg 3 engine. Does not open a connection."""
    cfg = settings.database
    return create_engine(
        settings.database_url,
        pool_size=cfg.pool_size,
        max_overflow=cfg.max_overflow,
        pool_timeout=cfg.pool_timeout,
        pool_recycle=cfg.pool_recycle,
        pool_pre_ping=cfg.pool_pre_ping,
        echo=cfg.echo,
        hide_parameters=True,  # keep bound values out of error messages/logs
        connect_args={
            "connect_timeout": cfg.connect_timeout,
            "application_name": "global-job-engine",
        },
    )


def describe_db_error(exc: BaseException) -> str:
    """Short, credential-free description of a database error."""
    original = getattr(exc, "orig", None) or exc
    message = " ".join(str(original).split()) or type(original).__name__
    return redact(message)


def check_connection(engine: Engine) -> DatabaseStatus:
    """Run a trivial query; raise ``DatabaseConnectionError`` on failure."""
    started = time.perf_counter()
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1")).scalar_one()
            name, version = conn.execute(
                text("SELECT current_database(), current_setting('server_version')")
            ).one()
    except SQLAlchemyError as exc:
        raise DatabaseConnectionError(
            f"Could not connect to PostgreSQL: {describe_db_error(exc)}"
        ) from exc
    latency_ms = round((time.perf_counter() - started) * 1000, 2)
    return DatabaseStatus(database=name, server_version=version, latency_ms=latency_ms)


class Database:
    """Owns the engine and session factory for one application instance."""

    def __init__(self, settings: Settings, engine: Engine | None = None) -> None:
        self.settings = settings
        self.engine = engine or create_db_engine(settings)
        self.session_factory: sessionmaker[Session] = sessionmaker(
            bind=self.engine, autoflush=False, expire_on_commit=False
        )

    @contextmanager
    def session(self) -> Iterator[Session]:
        """Transactional scope: commit on success, roll back on error, always close."""
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def check_connection(self) -> DatabaseStatus:
        return check_connection(self.engine)

    def dispose(self) -> None:
        self.engine.dispose()
        logger.info("Database connection pool disposed")
