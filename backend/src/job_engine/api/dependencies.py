"""FastAPI dependencies shared by route modules."""

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session

from job_engine.config.settings import Settings
from job_engine.database.connection import Database


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_database(request: Request) -> Database:
    return request.app.state.db


def get_db_session(db: Annotated[Database, Depends(get_database)]) -> Iterator[Session]:
    """Request-scoped session. Rolls back on error and always closes.

    Callers commit explicitly when they write.
    """
    session = db.session_factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


SettingsDep = Annotated[Settings, Depends(get_app_settings)]
DatabaseDep = Annotated[Database, Depends(get_database)]
DbSessionDep = Annotated[Session, Depends(get_db_session)]
