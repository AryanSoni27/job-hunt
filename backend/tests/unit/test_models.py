"""Model/metadata checks that need no database."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import configure_mappers
from sqlalchemy.schema import CreateIndex, CreateTable

import job_engine.models as models
from job_engine.database.base import Base
from job_engine.models.enums import JobStatus
from job_engine.utils.text import normalize_name

EXPECTED_TABLES = {
    "candidate_profiles",
    "candidate_skills",
    "skills",
    "companies",
    "company_career_sources",
    "company_discovery_records",
    "ats_providers",
    "jobs",
    "job_skills",
    "job_discovery_runs",
    "job_source_history",
    "job_duplicates",
    "job_match_results",
    "job_match_tasks",
    "candidate_profile_changes",
    "job_applications",
    "system_execution_logs",
    "search_queries",
    "search_results",
    "reports",
    "report_deliveries",
    "pipeline_runs",
    "pipeline_stage_runs",
}

# (table, column) -> ON DELETE rule
EXPECTED_FKS = {
    ("candidate_skills", "candidate_profile_id"): ("candidate_profiles", "CASCADE"),
    ("candidate_skills", "skill_id"): ("skills", "RESTRICT"),
    ("company_career_sources", "company_id"): ("companies", "RESTRICT"),
    ("company_career_sources", "ats_provider_id"): ("ats_providers", "RESTRICT"),
    ("company_discovery_records", "company_id"): ("companies", "RESTRICT"),
    ("company_discovery_records", "discovery_run_id"): ("job_discovery_runs", "SET NULL"),
    ("search_results", "search_query_id"): ("search_queries", "RESTRICT"),
    ("search_results", "discovery_run_id"): ("job_discovery_runs", "SET NULL"),
    ("search_results", "company_id"): ("companies", "RESTRICT"),
    ("search_results", "career_source_id"): ("company_career_sources", "RESTRICT"),
    ("jobs", "company_id"): ("companies", "RESTRICT"),
    ("jobs", "career_source_id"): ("company_career_sources", "RESTRICT"),
    ("job_skills", "job_id"): ("jobs", "CASCADE"),
    ("job_skills", "skill_id"): ("skills", "RESTRICT"),
    ("job_source_history", "job_id"): ("jobs", "RESTRICT"),
    ("job_duplicates", "job_id"): ("jobs", "RESTRICT"),
    ("job_match_tasks", "candidate_profile_id"): ("candidate_profiles", "RESTRICT"),
    ("job_match_tasks", "job_id"): ("jobs", "RESTRICT"),
    ("job_match_tasks", "match_result_id"): ("job_match_results", "RESTRICT"),
    ("candidate_profile_changes", "candidate_profile_id"): ("candidate_profiles", "RESTRICT"),
    ("job_duplicates", "duplicate_of_job_id"): ("jobs", "RESTRICT"),
    ("jobs", "duplicate_of_job_id"): ("jobs", "RESTRICT"),
    ("job_source_history", "discovery_run_id"): ("job_discovery_runs", "SET NULL"),
    ("job_match_results", "candidate_profile_id"): ("candidate_profiles", "RESTRICT"),
    ("job_match_results", "job_id"): ("jobs", "RESTRICT"),
    ("job_applications", "candidate_profile_id"): ("candidate_profiles", "RESTRICT"),
    ("job_applications", "job_id"): ("jobs", "RESTRICT"),
    ("reports", "candidate_profile_id"): ("candidate_profiles", "RESTRICT"),
    ("report_deliveries", "report_id"): ("reports", "RESTRICT"),
    ("pipeline_stage_runs", "pipeline_run_id"): ("pipeline_runs", "RESTRICT"),
}

MIGRATION = next(
    (Path(__file__).resolve().parents[2] / "migrations" / "versions").glob("*m2_core_schema.py")
)


def test_all_models_import_and_mappers_configure():
    configure_mappers()  # raises on broken relationships/back_populates
    assert len(models.__all__) == 23


def test_all_tables_registered_in_metadata():
    assert set(Base.metadata.tables) == EXPECTED_TABLES


def test_every_table_has_primary_key_and_created_at():
    for table in Base.metadata.tables.values():
        assert table.primary_key.columns, table.name
        assert "created_at" in table.c, table.name
        assert table.c.created_at.type.timezone is True, table.name


def test_all_datetime_columns_are_timezone_aware():
    for table in Base.metadata.tables.values():
        for column in table.c:
            if column.type.python_type.__name__ == "datetime":
                assert column.type.timezone, f"{table.name}.{column.name}"


def test_foreign_keys_and_delete_rules():
    found = {}
    for table in Base.metadata.tables.values():
        for fk in table.foreign_key_constraints:
            assert isinstance(fk, ForeignKeyConstraint)
            (column,) = fk.column_keys
            found[(table.name, column)] = (fk.referred_table.name, fk.ondelete)
    assert found == EXPECTED_FKS


def _unique_column_sets(table_name: str) -> set[tuple[str, ...]]:
    table = Base.metadata.tables[table_name]
    sets = {
        tuple(c.name for c in con.columns)
        for con in table.constraints
        if isinstance(con, UniqueConstraint)
    }
    sets |= {tuple(c.name for c in ix.columns) for ix in table.indexes if ix.unique}
    return sets


@pytest.mark.parametrize(
    ("table", "columns"),
    [
        ("skills", ("normalized_name",)),
        ("candidate_skills", ("candidate_profile_id", "skill_id")),
        ("job_skills", ("job_id", "skill_id")),
        ("ats_providers", ("normalized_name",)),
        ("companies", ("website_domain",)),
        ("companies", ("normalized_name",)),
        ("company_career_sources", ("source_url",)),
        ("company_career_sources", ("ats_provider_id", "board_identifier")),
        ("jobs", ("career_source_id", "external_job_id")),
        ("jobs", ("career_source_id", "source_url")),
        ("job_applications", ("candidate_profile_id", "job_id")),
        ("job_match_results", ("candidate_profile_id", "job_id")),
    ],
)
def test_unique_rules_declared(table, columns):
    assert columns in _unique_column_sets(table)


def test_enum_columns_have_check_constraints():
    table = Base.metadata.tables["jobs"]
    status_type = table.c.status.type
    assert status_type.native_enum is False
    assert set(status_type.enums) == {s.value for s in JobStatus}


def test_named_check_constraints_exist():
    checks = {
        (t.name, str(c.name))
        for t in Base.metadata.tables.values()
        for c in t.constraints
        if isinstance(c, CheckConstraint)
    }
    assert ("jobs", "ck_jobs_salary_range_valid") in checks
    assert (
        "company_career_sources",
        "ck_company_career_sources_ats_board_requires_provider",
    ) in checks
    assert ("job_applications", "ck_job_applications_applied_at_required_after_saved") in checks


def test_ddl_compiles_for_postgresql():
    dialect = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        assert "CREATE TABLE" in str(CreateTable(table).compile(dialect=dialect))
        for index in table.indexes:
            str(CreateIndex(index).compile(dialect=dialect))


def test_is_remote_is_generated_column():
    column = Base.metadata.tables["jobs"].c.is_remote
    assert column.computed is not None
    assert "remote_type = 'remote'" in str(column.computed.sqltext)


def test_updated_at_trigger_list_matches_models():
    """Every table with updated_at gets its trigger in some migration's UPDATED_AT_TABLES."""
    triggered: set[str] = set()
    for path in sorted(MIGRATION.parent.glob("*.py")):
        spec = importlib.util.spec_from_file_location(path.stem, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        triggered |= set(getattr(module, "UPDATED_AT_TABLES", ()))
    with_updated_at = {t.name for t in Base.metadata.tables.values() if "updated_at" in t.c}
    assert triggered == with_updated_at


def test_error_text_is_redacted_on_assignment():
    log = models.SystemExecutionLog(error_message="connect failed password=hunter2")
    assert "hunter2" not in log.error_message
    run = models.JobDiscoveryRun(error_summary="postgresql://u:hunter2@h/db down")
    assert "hunter2" not in run.error_summary
    source = models.CompanyCareerSource(last_error="token: abc123")
    assert "abc123" not in source.last_error


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("  Node.JS ", "node.js"), ("Google  Cloud", "google cloud"), ("ÄRZTE", "ärzte")],
)
def test_normalize_name(raw, expected):
    assert normalize_name(raw) == expected
