"""M7 career-page crawling persisted through the common pipeline (HTTP faked)."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from job_engine.models import (
    Company,
    CompanyCareerSource,
    Job,
    JobDiscoveryRun,
    JobSourceHistory,
    SystemExecutionLog,
)
from job_engine.models.enums import (
    CareerSourceType,
    CrawlStatus,
    DiscoveryRunType,
    ReviewStatus,
    RunStatus,
)
from job_engine.services.career_crawl import CareerCrawlService, CrawlNotAllowedError
from tests.helpers import FakeTransport, fixture_text, make_client

pytestmark = pytest.mark.integration
PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731
HTML = {"Content-Type": "text/html"}


def page(name: str):
    return (200, fixture_text(f"crawler/{name}"), HTML)


ROUTES = {
    "https://acme.com/robots.txt": [(404, "")],
    "https://acme.com/careers": [page("listing_jsonld.html")],
    "https://globex.com/robots.txt": [(404, "")],
    "https://globex.com/careers/jobs?page=2": [page("listing_page2.html")],
    "https://globex.com/careers/jobs/": [page("detail_generic.html")],
    "https://www.globex.com/robots.txt": [(404, "")],
    "https://www.globex.com/careers/jobs/4502": [page("detail_jsonld.html")],
    "https://globex.com/careers/jobs": [page("listing_links.html")],
    "https://blocked.com/robots.txt": [(404, "")],
    "https://blocked.com/careers": [page("challenge.html")],
    "https://pending.com/robots.txt": [(404, "")],
    "https://pending.com/careers": [page("listing_jsonld.html")],
}


def add_source(db, name: str, url: str, *, company_status=ReviewStatus.VERIFIED,
               source_status=ReviewStatus.VERIFIED, rules=None) -> uuid.UUID:
    with db.session() as session:
        company = Company(name=name, normalized_name=name.lower(), review_status=company_status)
        session.add(company)
        session.flush()
        source = CompanyCareerSource(company_id=company.id, source_type=CareerSourceType.CAREER_PAGE,
                                     source_url=url, review_status=source_status, crawl_rules=rules or {})
        session.add(source)
        session.flush()
        return source.id


def service_for(db, routes=None) -> tuple[CareerCrawlService, FakeTransport]:
    client, transport, _ = make_client(FakeTransport(dict(routes or ROUTES)), max_retries=0)
    return CareerCrawlService(db, db.settings, http=client, resolver=PUBLIC,
                              renderer_factory=lambda fetcher: None), transport


def count(db, model) -> int:
    with db.session() as session:
        return session.scalar(select(func.count()).select_from(model))


def test_crawl_run_persists_jobs_and_records_outcomes(committed_db):
    acme = add_source(committed_db, "Acme", "https://acme.com/careers")
    globex = add_source(committed_db, "Globex", "https://globex.com/careers/jobs")
    blocked = add_source(committed_db, "Blocked", "https://blocked.com/careers")
    pending = add_source(committed_db, "Pending", "https://pending.com/careers",
                         company_status=ReviewStatus.PENDING_REVIEW)
    service, transport = service_for(committed_db)

    report = service.run()
    assert report.status == RunStatus.PARTIALLY_SUCCEEDED.value
    by_id = {s.source_id: s for s in report.sources}
    assert str(pending) not in by_id  # pending_review companies are never crawled
    assert not any(c.url.startswith("https://pending.com") for c in transport.calls)
    assert by_id[str(acme)].status == "succeeded" and by_id[str(acme)].inserted == 2
    assert by_id[str(globex)].status == "succeeded" and by_id[str(globex)].inserted == 3
    assert by_id[str(blocked)].status == "blocked" and "bot challenge" in by_id[str(blocked)].reason

    with committed_db.session() as session:
        jobs = session.scalars(select(Job)).all()
        assert len(jobs) == 5
        java = next(j for j in jobs if j.external_job_id == "JD-1001")
        assert java.city == "Pune" and java.career_source_id == acme and java.company.name == "Acme"
        assert java.raw_data["extraction"] == "json_ld"
        sources = {s.id: s for s in session.scalars(select(CompanyCareerSource))}
        assert sources[acme].last_crawl_status == CrawlStatus.SUCCEEDED and sources[acme].last_error is None
        assert sources[acme].last_successful_fetch_at is not None
        assert sources[blocked].last_crawl_status == CrawlStatus.BLOCKED
        assert sources[blocked].last_error.startswith("blocked:")
        assert sources[blocked].last_successful_fetch_at is None
        assert sources[pending].last_crawl_status is None
        run = session.get(JobDiscoveryRun, uuid.UUID(report.run_id))
        assert run.run_type == DiscoveryRunType.CAREER_CRAWL and run.status == RunStatus.PARTIALLY_SUCCEEDED
        assert run.jobs_inserted == 5 and run.sources_processed == 3 and "blocked" in run.error_summary
        logs = session.scalars(select(SystemExecutionLog).where(
            SystemExecutionLog.component == "career_crawler")).all()
        assert len(logs) == 3

    # second run: same postings -> unchanged, no duplicates, no history noise
    service, _ = service_for(committed_db)
    again = service.run(source_ids=[acme, globex])
    assert again.status == RunStatus.SUCCEEDED.value
    assert again.totals()["inserted"] == 0 and again.totals()["unchanged"] == 5
    assert count(committed_db, Job) == 5


def test_failed_crawl_never_changes_jobs(committed_db):
    acme = add_source(committed_db, "Acme", "https://acme.com/careers")
    service, _ = service_for(committed_db)
    service.run()
    history_before = count(committed_db, JobSourceHistory)
    routes = {**ROUTES, "https://acme.com/careers": [(403, "denied")]}
    service, _ = service_for(committed_db, routes)
    report = service.run()
    assert report.status == RunStatus.FAILED.value and report.sources[0].status == "blocked"
    with committed_db.session() as session:
        assert {j.status.value for j in session.scalars(select(Job))} == {"active"}
        assert session.get(CompanyCareerSource, acme).last_crawl_status == CrawlStatus.BLOCKED
    assert count(committed_db, JobSourceHistory) == history_before


def test_dry_run_and_preview_write_nothing(committed_db):
    add_source(committed_db, "Acme", "https://acme.com/careers")
    service, _ = service_for(committed_db)
    report = service.run(dry_run=True)
    assert report.dry_run and report.run_id is None and report.sources[0].jobs == 2
    assert report.sources[0].sample_jobs[0]["title"] == "Senior Java Developer"
    preview = service.preview_url("https://globex.com/careers/jobs")
    assert preview.status == "succeeded" and preview.jobs == 3
    assert count(committed_db, Job) == 0 and count(committed_db, JobDiscoveryRun) == 0
    with committed_db.session() as session:
        assert session.scalars(select(CompanyCareerSource.last_crawl_status)).all() == [None]


def test_one_active_run_at_a_time(committed_db):
    service, _ = service_for(committed_db)
    service.start_run()
    with pytest.raises(CrawlNotAllowedError):
        service.start_run()


def test_crawler_api(committed_db):
    from job_engine.main import create_app

    acme = add_source(committed_db, "Acme", "https://acme.com/careers")
    add_source(committed_db, "Pending", "https://pending.com/careers", source_status=ReviewStatus.PENDING_REVIEW)
    app = create_app(settings=committed_db.settings, database=committed_db)
    with TestClient(app) as client:
        app.state.crawler, _ = service_for(committed_db)
        listed = client.get("/api/crawler/sources").json()
        assert {i["url"]: i["eligible"] for i in listed["items"]} == {
            "https://acme.com/careers": True, "https://pending.com/careers": False}
        assert "generic" in listed["strategies"]

        bad = client.put(f"/api/crawler/sources/{acme}/rules", json={"rules": {"nope": "a"}})
        assert bad.status_code == 422
        ok = client.put(f"/api/crawler/sources/{acme}/rules", json={"rules": {"title_selector": "h1"}})
        assert ok.status_code == 200 and ok.json()["crawl_rules"] == {"title_selector": "h1"}
        assert client.put(f"/api/crawler/sources/{uuid.uuid4()}/rules", json={"rules": {}}).status_code == 404

        preview = client.post("/api/crawler/preview", json={"url": "http://localhost:8000/careers"}).json()
        assert preview["status"] == "unsafe_url"
        dry = client.post("/api/crawler/runs", json={"dry_run": True}).json()
        assert dry["dry_run"] and dry["totals"]["jobs"] == 2

        started = client.post("/api/crawler/runs", json={})
        assert started.status_code == 202
        runs = client.get("/api/crawler/runs").json()
        assert runs[0]["status"] == "succeeded" and runs[0]["jobs_inserted"] == 2
    assert count(committed_db, Job) == 2
