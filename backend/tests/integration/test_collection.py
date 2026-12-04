"""ATS collection pipeline against the PostgreSQL test database (HTTP is faked)."""

from __future__ import annotations

import copy
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from job_engine.ats import get_adapter
from job_engine.models import (
    AtsProvider,
    Company,
    CompanyCareerSource,
    Job,
    JobDiscoveryRun,
    JobSourceHistory,
    SystemExecutionLog,
)
from job_engine.models.enums import CareerSourceType, JobStatus, ReviewStatus, RunStatus
from job_engine.services.collection import CollectionService, RunAlreadyActiveError
from tests.helpers import FakeTransport, load_fixture, make_client

pytestmark = pytest.mark.integration


def add_source(db, provider: str, board: str, company_name: str = "Example Corp",
               domain: str = "example.test") -> uuid.UUID:
    with db.session() as session:
        company = session.scalar(select(Company).where(Company.website_domain == domain))
        if company is None:
            company = Company(name=company_name, normalized_name=company_name.lower(),
                              website_domain=domain, review_status=ReviewStatus.VERIFIED)
            session.add(company)
        prov = session.scalar(select(AtsProvider).where(AtsProvider.normalized_name == provider))
        source = CompanyCareerSource(
            company=company, ats_provider=prov, source_type=CareerSourceType.ATS_BOARD,
            board_identifier=board, source_url=f"https://{provider}.test/{board}",
        )
        session.add(source)
        session.flush()
        return source.id


def service_for(db, transport: FakeTransport) -> CollectionService:
    client, _, _ = make_client(transport, max_retries=1)
    return CollectionService(db, client, db.settings)


def count(db, model) -> int:
    with db.session() as session:
        return session.scalar(select(func.count()).select_from(model))


def gh_url(board: str) -> str:
    return get_adapter("greenhouse").build_url(board)


def test_collect_inserts_jobs_and_records_run(committed_db):
    source_id = add_source(committed_db, "greenhouse", "examplecorp")
    transport = FakeTransport({gh_url("examplecorp"): [(200, load_fixture("ats/greenhouse_board.json"))]})
    report = service_for(committed_db, transport).run()

    assert report.status == "succeeded"
    assert report.totals()["inserted"] == 3 and report.totals()["skipped"] == 1
    with committed_db.session() as session:
        jobs = session.scalars(select(Job)).all()
        assert {j.external_job_id for j in jobs} == {"1001", "1002", "1003"}
        assert all(j.status == JobStatus.ACTIVE and j.content_hash for j in jobs)
        assert all(j.career_source_id == source_id for j in jobs)
        run = session.get(JobDiscoveryRun, uuid.UUID(report.run_id))
        assert run.status == RunStatus.SUCCEEDED and run.completed_at is not None
        assert (run.jobs_inserted, run.jobs_discovered, run.jobs_failed) == (3, 3, 1)
        source = session.get(CompanyCareerSource, source_id)
        assert source.last_successful_fetch_at is not None and source.last_error is None
        history = session.scalars(select(JobSourceHistory)).all()
        assert len(history) == 3 and {h.change_type for h in history} == {"created"}
        assert all(h.discovery_run_id == run.id for h in history)
        log = session.scalar(select(SystemExecutionLog))
        assert log.status == "succeeded" and log.records_processed == 3


def test_repeat_run_is_idempotent(committed_db):
    add_source(committed_db, "lever", "examplecorp")
    url = get_adapter("lever").build_url("examplecorp")
    transport = FakeTransport({url: [(200, load_fixture("ats/lever_board.json"))]})
    service = service_for(committed_db, transport)
    first = service.run()
    second = service.run()
    assert first.totals()["inserted"] == 3
    assert second.totals()["inserted"] == 0 and second.totals()["unchanged"] == 3
    assert count(committed_db, Job) == 3
    assert count(committed_db, JobSourceHistory) == 3  # no history for unchanged jobs


def test_changes_update_without_erasing_known_values(committed_db):
    add_source(committed_db, "greenhouse", "examplecorp")
    payload = load_fixture("ats/greenhouse_board.json")
    changed = copy.deepcopy(payload)
    changed["jobs"][0]["title"] = "Senior Backend Engineer (Java)"
    changed["jobs"][0]["location"] = None  # source stops stating the location
    transport = FakeTransport({gh_url("examplecorp"): [(200, payload), (200, changed)]})
    service = service_for(committed_db, transport)
    service.run()
    report = service.run()

    assert report.totals()["updated"] == 1
    with committed_db.session() as session:
        job = session.scalar(select(Job).where(Job.external_job_id == "1001"))
        assert job.title == "Senior Backend Engineer (Java)"
        assert job.normalized_title == "senior backend engineer (java)"
        assert job.location == "Pune, Maharashtra, India"  # kept, not nulled
        assert job.last_seen_at >= job.first_seen_at
        update = session.scalar(select(JobSourceHistory).where(
            JobSourceHistory.job_id == job.id, JobSourceHistory.change_type == "updated"))
        assert update.previous_values["title"] == "Backend Engineer (Java)"
        assert update.new_values["title"] == "Senior Backend Engineer (Java)"
        assert "content_hash" in update.new_values


def test_failure_is_isolated_per_source(committed_db):
    ok_source = add_source(committed_db, "greenhouse", "goodboard")
    bad_source = add_source(committed_db, "ashby", "badboard", "Other Co", "other.test")
    transport = FakeTransport({
        gh_url("goodboard"): [(200, load_fixture("ats/greenhouse_board.json"))],
        get_adapter("ashby").build_url("badboard"): [(503, "down")],
    })
    report = service_for(committed_db, transport).run()

    assert report.status == "partially_succeeded"
    statuses = {s.source_id: s.status for s in report.sources}
    assert statuses == {str(ok_source): "ok", str(bad_source): "failed"}
    with committed_db.session() as session:
        bad = session.get(CompanyCareerSource, bad_source)
        assert bad.last_error.startswith("ServerError") and bad.last_successful_fetch_at is None
        run = session.get(JobDiscoveryRun, uuid.UUID(report.run_id))
        assert run.status == RunStatus.PARTIALLY_SUCCEEDED
        assert "ashby/badboard" in run.error_summary
        failed_logs = session.scalars(select(SystemExecutionLog).where(
            SystemExecutionLog.status == "failed")).all()
        assert len(failed_logs) == 1
    assert count(committed_db, Job) == 3


def test_failed_fetch_never_closes_existing_jobs(committed_db):
    add_source(committed_db, "greenhouse", "examplecorp")
    transport = FakeTransport({gh_url("examplecorp"): [
        (200, load_fixture("ats/greenhouse_board.json")), (500, "boom"),
    ]})
    service = service_for(committed_db, transport)
    service.run()
    report = service.run()
    assert report.status == "failed"
    with committed_db.session() as session:
        statuses = set(session.scalars(select(Job.status)).all())
    assert statuses == {JobStatus.ACTIVE}


def test_malformed_payload_recorded_as_failure(committed_db):
    add_source(committed_db, "greenhouse", "examplecorp")
    transport = FakeTransport({gh_url("examplecorp"): [(200, {"unexpected": True})]})
    report = service_for(committed_db, transport).run()
    assert report.sources[0].error_type == "PayloadError"
    assert count(committed_db, Job) == 0


def test_reappearing_job_is_reopened_with_history(committed_db):
    add_source(committed_db, "greenhouse", "examplecorp")
    transport = FakeTransport({gh_url("examplecorp"): [(200, load_fixture("ats/greenhouse_board.json"))]})
    service = service_for(committed_db, transport)
    service.run()
    with committed_db.session() as session:
        job = session.scalar(select(Job).where(Job.external_job_id == "1002"))
        job.status = JobStatus.EXPIRED
    report = service.run()
    assert report.totals()["reopened"] == 1
    with committed_db.session() as session:
        job = session.scalar(select(Job).where(Job.external_job_id == "1002"))
        assert job.status == JobStatus.ACTIVE and job.closed_at is None
        reopened = session.scalar(select(JobSourceHistory).where(
            JobSourceHistory.change_type == "reopened"))
        assert reopened.previous_values["status"] == "expired"


def test_dry_run_writes_nothing(committed_db):
    add_source(committed_db, "ashby", "examplecorp")
    url = get_adapter("ashby").build_url("examplecorp")
    transport = FakeTransport({url: [(200, load_fixture("ats/ashby_board.json"))]})
    report = service_for(committed_db, transport).run(dry_run=True)
    assert report.dry_run and report.run_id is None
    assert report.sources[0].fetched == 2 and report.sources[0].inserted == 0
    assert count(committed_db, Job) == 0
    assert count(committed_db, JobDiscoveryRun) == 0
    assert count(committed_db, SystemExecutionLog) == 0


def test_selection_by_source_and_provider(committed_db):
    gh = add_source(committed_db, "greenhouse", "one")
    add_source(committed_db, "lever", "two")
    service = service_for(committed_db, FakeTransport())
    with committed_db.session() as session:
        assert [s.id for s in service.select_sources(session, [gh])] == [gh]
        assert [s.board_identifier for s in service.select_sources(session, provider="lever")] == ["two"]
        session.get(CompanyCareerSource, gh).is_active = False
        session.flush()
        assert [s.board_identifier for s in service.select_sources(session)] == ["two"]


def test_concurrent_runs_are_blocked(committed_db):
    service = service_for(committed_db, FakeTransport())
    service.start_run()
    with pytest.raises(RunAlreadyActiveError):
        service.start_run()


def test_api_trigger_and_status(committed_db):
    from job_engine.main import create_app

    add_source(committed_db, "greenhouse", "examplecorp")
    transport = FakeTransport({gh_url("examplecorp"): [(200, load_fixture("ats/greenhouse_board.json"))]})
    app = create_app(committed_db.settings, database=committed_db)
    client_http, _, _ = make_client(transport)
    app.state.collection = CollectionService(committed_db, client_http, committed_db.settings)
    with TestClient(app) as client:
        preview = client.post("/api/collection/runs", json={"dry_run": True})
        assert preview.status_code == 202
        assert preview.json()["dry_run"] is True and preview.json()["totals"]["fetched"] == 3

        started = client.post("/api/collection/runs", json={"provider": "greenhouse"})
        assert started.status_code == 202
        run_id = started.json()["run_id"]
        # TestClient runs background tasks before returning.
        run = client.get(f"/api/collection/runs/{run_id}").json()
        assert run["status"] == "succeeded" and run["jobs_inserted"] == 3
        assert client.get("/api/collection/runs").json()[0]["id"] == run_id

        assert client.post("/api/collection/runs", json={"provider": "nope"}).status_code == 422
        assert client.get(f"/api/collection/runs/{uuid.uuid4()}").status_code == 404
