"""M4 providers through the shared M3 pipeline (PostgreSQL test DB, HTTP faked)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from job_engine.ats import get_adapter
from job_engine.models import Job, JobSourceHistory
from job_engine.models.enums import RemoteType
from tests.helpers import FakeTransport, fixture_text, load_fixture
from tests.integration.test_collection import add_source, count, service_for

pytestmark = pytest.mark.integration

WD_BASE = "https://examplecorp.wd5.myworkdayjobs.com/wday/cxs/examplecorp/External"


def all_fixture_routes() -> FakeTransport:
    return FakeTransport({
        get_adapter("workable").build_url("examplecorp"):
            [(200, load_fixture("ats/workable_account.json"))],
        get_adapter("recruitee").build_url("examplecorp"):
            [(200, load_fixture("ats/recruitee_offers.json"))],
        get_adapter("personio").build_url("examplegmbh"):
            [(200, fixture_text("ats/personio_feed.xml"))],
        get_adapter("teamtailor").build_url("exampleab"):
            [(200, fixture_text("ats/teamtailor_jobs.rss"))],
        f"{WD_BASE}/jobs": [(200, load_fixture("ats/workday_list.json"))],
        f"{WD_BASE}/job/Pune-India/": [(200, load_fixture("ats/workday_detail.json"))],
    })


def add_all_sources(db) -> None:
    add_source(db, "workable", "examplecorp", "Example Corp", "example.test")
    add_source(db, "recruitee", "examplecorp")
    add_source(db, "personio", "examplegmbh", "Example GmbH", "example-gmbh.test")
    add_source(db, "teamtailor", "exampleab", "Example AB", "example-ab.test")
    add_source(db, "workday", "examplecorp.wd5/External")
    add_source(db, "smartrecruiters", "examplecorp")


def test_all_m4_providers_ingest_and_are_idempotent(committed_db):
    add_all_sources(committed_db)
    transport = all_fixture_routes()
    report = service_for(committed_db, transport).run()

    providers = {s.provider for s in report.sources}
    assert providers == {"workable", "recruitee", "personio", "teamtailor", "workday"}
    assert report.status == "succeeded", [s.error for s in report.sources]
    # 2 workable + 2 recruitee + 3 personio + 2 teamtailor + 2 workday
    assert report.totals()["inserted"] == 11
    assert not any("smartrecruiters" in c.url for c in transport.calls)

    with committed_db.session() as session:
        hybrid = session.scalar(select(Job).where(Job.external_job_id == "501001"))
        assert hybrid.remote_type == RemoteType.HYBRID and hybrid.salary_currency == "EUR"
        personio = session.scalar(select(Job).where(Job.external_job_id == "1700001"))
        assert personio.experience_min_years == 2 and "Hibernate" in personio.description

    history_before = count(committed_db, JobSourceHistory)
    second = service_for(committed_db, all_fixture_routes()).run()
    totals = second.totals()
    assert totals["inserted"] == 0 and totals["updated"] == 0
    assert totals["unchanged"] == 11
    assert count(committed_db, Job) == 11
    assert count(committed_db, JobSourceHistory) == history_before


def test_unsupported_provider_is_excluded_from_selection(committed_db):
    add_source(committed_db, "smartrecruiters", "examplecorp")
    with committed_db.session() as session:
        service = service_for(committed_db, FakeTransport())
        assert service.select_sources(session) == []
        assert service.select_sources(session, provider="smartrecruiters") == []


def test_preview_of_unsupported_provider_reports_reason(committed_db):
    transport = FakeTransport()
    item = service_for(committed_db, transport).preview("smartrecruiters", "examplecorp")
    assert item.status == "failed" and item.error_type == "UnsupportedProviderError"
    assert "robots.txt" in item.error and transport.calls == []


def test_providers_endpoint_lists_support_levels(committed_db):
    from job_engine.main import create_app

    with TestClient(create_app(settings=committed_db.settings, database=committed_db)) as client:
        body = client.get("/api/collection/providers").json()
        assert body["support"]["workday"] == "partial"
        assert body["support"]["smartrecruiters"] == "unsupported"
        assert "smartrecruiters" not in body["providers"]
        response = client.post("/api/collection/runs",
                               json={"provider": "smartrecruiters", "dry_run": True})
        assert response.status_code == 422
