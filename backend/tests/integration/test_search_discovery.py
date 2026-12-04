"""M6 search discovery against the PostgreSQL test database (provider mocked)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from job_engine.config.settings import SearchConfig
from job_engine.models import (
    Company,
    CompanyCareerSource,
    CompanyDiscoveryRecord,
    Job,
    JobDiscoveryRun,
    SearchQuery,
    SearchResult,
)
from job_engine.models.enums import ReviewStatus, RunStatus
from job_engine.search.providers import (
    RawSearchResult,
    SearchBlockedError,
    SearchProvider,
    SearchUnavailableError,
)
from job_engine.services.search_discovery import SearchDiscoveryService, SearchNotAllowedError

pytestmark = pytest.mark.integration

ANSWER = [
    RawSearchResult(1, "https://boards.greenhouse.io/acme/jobs/4012345?gh_src=abc",
                    "Job Application for Java Developer at Acme", "Pune, India"),
    RawSearchResult(2, "https://boards.greenhouse.io/acme/jobs/4012345", "dup after canonicalization", None),
    RawSearchResult(3, "https://www.linkedin.com/jobs/view/1", "Java Developer - LinkedIn", None),
    RawSearchResult(4, "https://globex.io/careers", "Careers at Globex", "Join our team"),
    RawSearchResult(5, "https://jobs.lever.co/mystery/1b2c3d4e-1111-2222-3333-444455556666",
                    "Senior Java Developer", "Remote"),
    RawSearchResult(6, "https://en.wikipedia.org/wiki/Java", "Java", None),
    RawSearchResult(7, "https://initech.com/careers/java-developer-pune", "Java Developer", None),
]


class FakeProvider(SearchProvider):
    key = "fake"
    description = "scripted"

    def __init__(self, answers=None):
        self.answers = list(answers or [])  # per call: list of results or an exception
        self.calls: list[tuple[str, str]] = []

    def search(self, query, *, region, max_results):
        self.calls.append((query, region))
        answer = self.answers.pop(0) if self.answers else []
        if isinstance(answer, Exception):
            raise answer
        return answer[:max_results]


class Clock:
    def __init__(self):
        self.now = datetime(2026, 12, 4, 10, tzinfo=timezone.utc)

    def __call__(self):
        return self.now


SMALL = SearchConfig(roles=["Java Developer", "Spring Boot Developer"], india_locations=["Pune"],
                     ats_sites=[], ats_site_locations=[], max_queries_per_run=3,
                     delay_between_queries_seconds=7, delay_jitter_seconds=0,
                     max_consecutive_failures=2, max_consecutive_empty=2)


def service(db, provider, clock=None, config=SMALL):
    settings = db.settings.model_copy(update={"search": config})
    sleeps: list[float] = []
    svc = SearchDiscoveryService(db, settings, providers={"fake": provider}, sleep=sleeps.append,
                                 clock=clock or Clock(), jitter=lambda: 0.0)
    return svc, sleeps


def count(db, model):
    with db.session() as session:
        return session.scalar(select(func.count()).select_from(model))


def test_run_classifies_resolves_and_caches(committed_db):
    with committed_db.session() as session:  # an existing company on globex.io
        session.add(Company(name="Globex", normalized_name="globex", website_domain="globex.io",
                            review_status=ReviewStatus.VERIFIED))
    provider = FakeProvider([ANSWER, ANSWER[:1], []])
    clock = Clock()
    one_role = SMALL.model_copy(update={"roles": ["Java Developer"]})  # exactly 3 queries
    svc, sleeps = service(committed_db, provider, clock, one_role)
    report = svc.run(provider="fake")

    assert report.status == "succeeded", report.stopped_reason
    assert [q.status for q in report.queries] == ["succeeded", "succeeded", "empty"]
    assert sleeps == [7, 7]  # paced between queries
    by_url = {}
    for r in report.results:
        by_url.setdefault(r["url"], r)  # first occurrence
    acme = by_url["https://boards.greenhouse.io/acme/jobs/4012345"]
    assert (acme["classification"], acme["resolution"]) == ("job_listing", "new_company")
    assert by_url["https://linkedin.com/jobs/view/1"]["resolution"] == "ignored"
    assert by_url["https://globex.io/careers"]["resolution"] == "new_source"
    assert by_url["https://jobs.lever.co/mystery/1b2c3d4e-1111-2222-3333-444455556666"]["resolution"] \
        == "needs_review"  # board known, company name not stated
    assert by_url["https://initech.com/careers/java-developer-pune"]["resolution"] == "needs_review"
    # second query returned the same Acme listing: resolved once, then marked duplicate
    assert [r["resolution"] for r in report.results if "acme" in r["url"]] == ["new_company", "duplicate"]

    with committed_db.session() as session:
        acme_co = session.scalar(select(Company).where(Company.name == "Acme"))
        assert acme_co.review_status == ReviewStatus.PENDING_REVIEW and acme_co.discovery_source.value == "search_engine"
        source = session.scalar(select(CompanyCareerSource).where(CompanyCareerSource.board_identifier == "acme"))
        assert source.review_status == ReviewStatus.PENDING_REVIEW and source.company_id == acme_co.id
        record = session.scalar(select(CompanyDiscoveryRecord).where(
            CompanyDiscoveryRecord.company_id == acme_co.id))
        assert record.source_name == "search:fake" and record.raw_data["query"]
        globex_source = session.scalar(select(CompanyCareerSource).where(
            CompanyCareerSource.source_url == "https://globex.io/careers"))
        assert globex_source.review_status == ReviewStatus.PENDING_REVIEW
        row = session.scalar(select(SearchResult).where(SearchResult.canonical_url.like("%acme/jobs%"))
                             .order_by(SearchResult.first_seen_at).limit(1))
        assert row.snippet == "Pune, India" and row.rank == 1 and row.details["provider"] == "greenhouse"
        run = session.get(JobDiscoveryRun, __import__("uuid").UUID(report.run_id))
        assert run.status == RunStatus.SUCCEEDED and run.run_type.value == "search_discovery"
    assert count(committed_db, Job) == 0  # snippets never become job records
    results_before = count(committed_db, SearchResult)

    # cached: the same queries are not repeated within the refresh interval
    clock.now += timedelta(hours=1)
    again = svc.run(provider="fake")
    assert again.queries == [] and len(provider.calls) == 3

    # after the refresh interval the queries are due again; seen results are refreshed only
    clock.now += timedelta(hours=SMALL.refresh_after_hours + 1)
    provider.answers = [ANSWER]
    svc.run(provider="fake", max_queries=1)
    with committed_db.session() as session:
        seen = session.scalar(select(func.max(SearchResult.seen_count)))
        assert seen == 2
    assert count(committed_db, SearchResult) == results_before


def test_blocked_provider_stops_and_cools_down(committed_db):
    provider = FakeProvider([ANSWER[:1], SearchBlockedError("CAPTCHA challenge"), ANSWER])
    clock = Clock()
    svc, _ = service(committed_db, provider, clock)
    report = svc.run(provider="fake")
    assert [q.status for q in report.queries] == ["succeeded", "blocked"]
    assert len(provider.calls) == 2  # stopped immediately, third query never sent
    assert report.status == "partially_succeeded" and report.blocked_until
    with pytest.raises(SearchNotAllowedError, match="cooling down"):
        svc.run(provider="fake")
    with pytest.raises(SearchNotAllowedError):
        svc.run(provider="fake", dry_run=True)  # dry runs do not bypass the cooldown either
    clock.now += timedelta(hours=SMALL.blocked_cooldown_hours + 1)
    assert svc.run(provider="fake").status in ("succeeded", "partially_succeeded")


def test_failures_and_silent_blocks(committed_db):
    provider = FakeProvider([SearchUnavailableError("timeout"), SearchUnavailableError("timeout"), ANSWER])
    svc, _ = service(committed_db, provider)
    report = svc.run(provider="fake")
    assert [q.status for q in report.queries] == ["failed", "failed"]
    assert report.status == "failed" and "consecutive" in report.stopped_reason
    with committed_db.session() as session:
        failed = session.scalars(select(SearchQuery).where(SearchQuery.last_status == "failed")).all()
        assert len(failed) == 2 and all(q.next_allowed_at and q.last_error for q in failed)

    provider2 = FakeProvider([[], []])
    svc2, _ = service(committed_db, provider2)
    report2 = svc2.run(provider="fake")
    assert report2.blocked_until and "possible block" in report2.stopped_reason
    with pytest.raises(SearchNotAllowedError):
        svc2.run(provider="fake")


def test_dry_run_writes_nothing(committed_db):
    svc, _ = service(committed_db, FakeProvider([ANSWER, ANSWER, ANSWER, ANSWER]))
    report = svc.run(provider="fake", dry_run=True, max_queries=50)
    assert report.dry_run and len(report.queries) == SMALL.max_dry_run_queries
    assert report.results and report.run_id is None
    for model in (SearchQuery, SearchResult, Company, CompanyCareerSource, JobDiscoveryRun):
        assert count(committed_db, model) == 0


def test_unknown_provider_refused(committed_db):
    svc, _ = service(committed_db, FakeProvider())
    with pytest.raises(SearchNotAllowedError):
        svc.run(provider="google")


def test_api(committed_db):
    from job_engine.main import create_app

    app = create_app(settings=committed_db.settings, database=committed_db)
    with TestClient(app) as client:
        svc, _ = service(committed_db, FakeProvider([ANSWER]))
        app.state.search = svc
        plan = client.get("/api/search/plan", params={"provider": "fake"}).json()
        assert plan["enabled"] and plan["total"] == 6 and plan["due"] == 6
        dry = client.post("/api/search/runs", json={"provider": "fake", "dry_run": True, "max_queries": 1})
        assert dry.status_code == 202 and dry.json()["dry_run"] is True
        assert client.post("/api/search/runs", json={"provider": "nope"}).status_code == 422
        svc.providers["fake"].answers = [ANSWER]
        started = client.post("/api/search/runs", json={"provider": "fake", "max_queries": 1})
        assert started.status_code == 202  # background task ran within the test client
        results = client.get("/api/search/results", params={"classification": "job_listing"}).json()
        assert results["total"] >= 1
        assert client.get("/api/search/runs").json()[0]["status"] == "succeeded"
        assert client.get("/api/discovery/runs").json() == []
