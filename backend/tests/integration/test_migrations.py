"""Alembic upgrade/downgrade against a real PostgreSQL test database."""

from __future__ import annotations

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Engine, inspect, text

import job_engine.models  # noqa: F401
from job_engine.database.base import Base

from .conftest import run_alembic

pytestmark = pytest.mark.integration

M1_BASELINE = "f32c2045b7f6"
HEAD = "6b1ba468e883"  # latest migration (M11)


def _tables(engine: Engine) -> set[str]:
    return set(inspect(engine).get_table_names()) - {"alembic_version"}


def _version(engine: Engine) -> str | None:
    with engine.connect() as conn:
        return conn.scalar(text("SELECT version_num FROM alembic_version"))


def test_upgrade_creates_every_model_table(migrated_engine: Engine):
    assert _version(migrated_engine) == HEAD
    assert _tables(migrated_engine) == set(Base.metadata.tables)


def test_database_matches_models_no_drift(migrated_engine: Engine):
    with migrated_engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_updated_at_triggers_installed(migrated_engine: Engine):
    with migrated_engine.connect() as conn:
        triggers = set(
            conn.scalars(
                text("SELECT tgname FROM pg_trigger WHERE tgname LIKE 'trg_%_set_updated_at'")
            )
        )
    expected = {
        f"trg_{t.name}_set_updated_at"
        for t in Base.metadata.tables.values()
        if "updated_at" in t.c
    }
    assert triggers == expected


def test_downgrade_to_m1_then_upgrade_again(migrated_engine: Engine):
    run_alembic(migrated_engine, "downgrade", M1_BASELINE)
    try:
        assert _version(migrated_engine) == M1_BASELINE
        assert _tables(migrated_engine) == set()
        with migrated_engine.connect() as conn:
            assert conn.scalar(text("SELECT to_regproc('set_updated_at')")) is None
    finally:
        run_alembic(migrated_engine, "upgrade", "head")
    assert _version(migrated_engine) == HEAD
    assert _tables(migrated_engine) == set(Base.metadata.tables)
