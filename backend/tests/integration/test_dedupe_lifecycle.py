"""M8 deduplication, lifecycle and reprocessing against PostgreSQL."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from job_engine.ats import get_adapter
from job_engine.models import (
    AtsProvider,
    Company,
    CompanyCareerSource,
    Job,
    JobDuplicate,
    JobSourceHistory,
)
from job_engine.models.enums import (
    CareerSourceType,
    DuplicateMethod,
    DuplicateStatus,
    JobChangeType,
    JobStatus,
    ReviewStatus,
)
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services import dedupe
from job_engine.services.collection import CollectionService
from job_engine.services.job_ingest import ingest_jobs
from job_engine.services.job_maintenance import JobMaintenanceService
from job_engine.services.pipeline import after_ingest
from tests.helpers import FakeTransport, make_client

pytestmark = pytest.mark.integration
T0 = datetime(2026, 11, 1, 9, 0, tzinfo=timezone.utc)
DESC = "<p>Build Spring Boot microservices with Java 17 and PostgreSQL.</p>"


def add_company(db, name: str = "Acme") -> uuid.UUID:
    with db.session() as session:
        company = Company(name=name, normalized_name=name.lower(), review_status=ReviewStatus.VERIFIED)
        session.add(company)
        session.flush()
        return company.id


def add_source(db, company_id: uuid.UUID, url: str, provider: str | None = None, board: str | None = None):
    with db.session() as session:
        prov = session.scalar(select(AtsProvider).where(AtsProvider.normalized_name == provider)) \
            if provider else None
        source = CompanyCareerSource(
            company_id=company_id, ats_provider_id=prov.id if prov else None, board_identifier=board,
            source_type=CareerSourceType.ATS_BOARD if provider else CareerSourceType.CAREER_PAGE,
            source_url=url)
        session.add(source)
        session.flush()
        return source.id


def job(title="Senior Java Developer", url="https://acme.com/careers/jobs/1", ext=None, **kw) -> CollectedJob:
    return CollectedJob(title=title, source_url=url, external_job_id=ext, **kw)


def observe(db, source_id, jobs, at=T0, *, complete=True):
    with db.session() as session:
        source = session.get(CompanyCareerSource, source_id)
        stats = ingest_jobs(session, source, jobs, seen_at=at)
        post = after_ingest(session, source, stats, at, db.settings, complete=complete)
        return stats, post


def all_jobs(db) -> list[Job]:
    with db.session() as session:
        rows = session.scalars(select(Job).order_by(Job.first_seen_at, Job.title)).all()
        session.expunge_all()
        return rows


def pairs(db) -> list[JobDuplicate]:
    with db.session() as session:
        rows = session.scalars(select(JobDuplicate)).all()
        session.expunge_all()
        return rows


# ------------------------------------------------------ within one source ---
def test_exact_and_canonical_url_identity_within_source(committed_db):
    company = add_company(committed_db)
    source = add_source(committed_db, company, "https://acme.com/careers")
    observe(committed_db, source, [job(url="https://acme.com/careers/jobs/1?utm_source=li")])
    stats, _ = observe(committed_db, source, [job(url="https://www.acme.com/careers/jobs/1#apply")],
                       at=T0 + timedelta(days=1))
    assert stats.inserted == 0 and stats.matched_by_canonical_url == 1
    stats, _ = observe(committed_db, source, [job(url="https://acme.com/careers/jobs/1", ext="R-1")],
                       at=T0 + timedelta(days=2))
    assert stats.inserted == 0  # the ID appeared later: same row, ID adopted
    rows = all_jobs(committed_db)
    assert len(rows) == 1 and rows[0].external_job_id == "R-1"
    assert rows[0].canonical_url == "https://acme.com/careers/jobs/1"


def test_conflicting_external_ids_are_never_merged(committed_db):
    company = add_company(committed_db)
    source = add_source(committed_db, company, "https://acme.com/careers")
    # one listing page publishing two postings (no own URLs): same URL, different IDs
    observe(committed_db, source, [job(url="https://acme.com/careers", ext="A", title="Java Developer"),
                                   job(url="https://acme.com/careers", ext="B", title="QA Engineer")])
    observe(committed_db, source, [job(url="https://acme.com/careers", ext="A", title="Java Developer"),
                                   job(url="https://acme.com/careers", ext="B", title="QA Engineer")],
            at=T0 + timedelta(days=1))
    assert len(all_jobs(committed_db)) == 2 and pairs(committed_db) == []


# ------------------------------------------------------------ cross-source ---
def test_cross_source_canonical_url_links_with_audit(committed_db):
    company = add_company(committed_db)
    ats = add_source(committed_db, company, "https://boards.greenhouse.io/acme", "greenhouse", "acme")
    page = add_source(committed_db, company, "https://acme.com/careers")
    gh_url = "https://boards.greenhouse.io/acme/jobs/4001"
    observe(committed_db, ats, [job(url=gh_url, ext="4001", description_html=DESC, location="Pune, India")])
    # the careers page lists the same posting, applying through the Greenhouse URL
    observe(committed_db, page, [job(url="https://acme.com/careers/java-dev", application_url=gh_url + "?gh_src=x",
                                     description_html="<p>Different page text</p>")],
            at=T0 + timedelta(hours=2))
    (record,) = pairs(committed_db)
    assert record.method == DuplicateMethod.CANONICAL_URL and record.status == DuplicateStatus.LINKED
    assert record.reason["url"] == gh_url
    first, second = all_jobs(committed_db)
    assert first.duplicate_of_job_id is None and second.duplicate_of_job_id == first.id
    with committed_db.session() as session:
        linked = session.scalars(select(JobSourceHistory).where(
            JobSourceHistory.change_type == JobChangeType.DUPLICATE_LINKED)).all()
        assert len(linked) == 1 and linked[0].new_values["method"] == "canonical_url"


def test_shared_generic_apply_url_does_not_link(committed_db):
    company = add_company(committed_db)
    page = add_source(committed_db, company, "https://acme.com/careers")
    ats = add_source(committed_db, company, "https://acme.workable.com", "workable", "acme")
    observe(committed_db, page, [
        job(title="Java Developer", url="https://acme.com/careers/1", application_url="https://acme.com/apply"),
        job(title="QA Engineer", url="https://acme.com/careers/2", application_url="https://acme.com/apply")])
    observe(committed_db, ats, [job(title="Data Analyst", url="https://apply.workable.com/acme/j/X",
                                    application_url="https://acme.com/apply")])
    assert pairs(committed_db) == []


def test_content_hash_links_only_with_description(committed_db):
    company = add_company(committed_db)
    a = add_source(committed_db, company, "https://acme.com/careers")
    b = add_source(committed_db, company, "https://acme.recruitee.com", "recruitee", "acme")
    observe(committed_db, a, [job(url="https://acme.com/careers/7", description_html=DESC, location="Pune, India"),
                              job(title="QA Engineer", url="https://acme.com/careers/8", location="Pune, India")])
    observe(committed_db, b, [job(url="https://acme.recruitee.com/o/java", description_html=DESC,
                                  location="Pune, India"),
                              job(title="QA Engineer", url="https://acme.recruitee.com/o/qa", location="Pune, India")],
            at=T0 + timedelta(hours=1))
    found = {(p.method, p.status) for p in pairs(committed_db)}
    assert found == {(DuplicateMethod.CONTENT_HASH, DuplicateStatus.LINKED),
                     (DuplicateMethod.CONTENT_HASH, DuplicateStatus.CANDIDATE)}


def test_false_positive_avoidance(committed_db):
    acme, globex = add_company(committed_db, "Acme"), add_company(committed_db, "Globex")
    s1 = add_source(committed_db, acme, "https://acme.com/careers")
    s2 = add_source(committed_db, globex, "https://globex.com/careers")
    observe(committed_db, s1, [
        job(url="https://acme.com/careers/1", description_html=DESC, location="Pune, India"),
        job(title="Java Developer", url="https://acme.com/careers/2", description_html="<p>x</p>",
            location="Pune, India"),  # similar title (0.67) -> not related
        job(url="https://acme.com/careers/3", description_html="<p>Other team</p>",
            location="Bengaluru, India"),  # same title, other city -> not related
    ])
    observe(committed_db, s2, [job(url="https://globex.com/careers/1", description_html=DESC,
                                   location="Pune, India")])  # identical content, other company
    assert pairs(committed_db) == []
    assert all(j.duplicate_of_job_id is None for j in all_jobs(committed_db))


def test_candidate_review_confirm_reject_unlink(committed_db):
    company = add_company(committed_db)
    a = add_source(committed_db, company, "https://acme.com/careers")
    b = add_source(committed_db, company, "https://acme.workable.com", "workable", "acme")
    observe(committed_db, a, [job(url="https://acme.com/careers/1", description_html=DESC, location="Pune, India")])
    observe(committed_db, b, [job(title="Sr. Java Developer", url="https://apply.workable.com/acme/j/1",
                                  description_html="<p>Slightly different text</p>", location="Pune, India")],
            at=T0 + timedelta(hours=1))
    (record,) = pairs(committed_db)
    assert (record.method, record.status) == (DuplicateMethod.TITLE_LOCATION, DuplicateStatus.CANDIDATE)
    assert all(j.duplicate_of_job_id is None for j in all_jobs(committed_db))  # candidates never merge

    with committed_db.session() as session:
        rec = session.get(JobDuplicate, record.id)
        with pytest.raises(ValueError):
            dedupe.resolve(session, rec, "unlink")
        dedupe.resolve(session, rec, "confirm", "same req")
    first, second = all_jobs(committed_db)
    assert second.duplicate_of_job_id == first.id
    with committed_db.session() as session:
        dedupe.resolve(session, session.get(JobDuplicate, record.id), "unlink", "different teams")
    assert all(j.duplicate_of_job_id is None for j in all_jobs(committed_db))
    # rejected pairs are never suggested again, even after re-running dedupe
    report = JobMaintenanceService(committed_db, committed_db.settings).dedupe(mode="apply")
    assert report.changed == 0 and len(pairs(committed_db)) == 1
    with committed_db.session() as session:
        types = [h.change_type for h in session.scalars(select(JobSourceHistory).order_by(JobSourceHistory.id))]
        assert JobChangeType.DUPLICATE_LINKED in types and JobChangeType.DUPLICATE_UNLINKED in types


# --------------------------------------------------------------- lifecycle ---
def five_jobs():
    return [job(title=f"Engineer {i}", url=f"https://acme.com/careers/{i}") for i in range(5)]


def test_closure_needs_repeated_complete_fetches_and_grace(committed_db):
    company = add_company(committed_db)
    source = add_source(committed_db, company, "https://acme.com/careers")
    observe(committed_db, source, five_jobs())
    four = five_jobs()[:4]
    _, post = observe(committed_db, source, four, at=T0 + timedelta(days=1))
    assert post["lifecycle"]["counted"] and post["lifecycle"]["missing"] == 1
    observe(committed_db, source, four, at=T0 + timedelta(days=2))
    _, post = observe(committed_db, source, four, at=T0 + timedelta(days=3))
    gone = next(j for j in all_jobs(committed_db) if j.title == "Engineer 4")
    assert gone.missed_fetch_count == 3 and gone.status == JobStatus.ACTIVE  # grace (7 days) not over
    _, post = observe(committed_db, source, four, at=T0 + timedelta(days=8))
    assert post["lifecycle"]["expired"] == 1
    gone = next(j for j in all_jobs(committed_db) if j.title == "Engineer 4")
    assert gone.status == JobStatus.EXPIRED and gone.closed_at == T0 + timedelta(days=8)
    assert sum(j.status == JobStatus.ACTIVE for j in all_jobs(committed_db)) == 4

    # listed again -> re-opened with history; the expiry stays in the history
    stats, _ = observe(committed_db, source, five_jobs(), at=T0 + timedelta(days=9))
    assert stats.reopened == 1
    with committed_db.session() as session:
        back = session.get(Job, gone.id)
        assert back.status == JobStatus.ACTIVE and back.missed_fetch_count == 0 and back.closed_at is None
        changes = [h.change_type for h in session.scalars(select(JobSourceHistory).where(
            JobSourceHistory.job_id == gone.id).order_by(JobSourceHistory.id))]
        assert changes == [JobChangeType.CREATED, JobChangeType.EXPIRED, JobChangeType.REOPENED]


@pytest.mark.parametrize("jobs, complete, reason", [
    (lambda: five_jobs()[:4], False, "incomplete fetch"),
    (lambda: five_jobs()[:2], True, "suspicious drop"),
])
def test_incomplete_or_suspicious_fetches_never_count(committed_db, jobs, complete, reason):
    company = add_company(committed_db)
    source = add_source(committed_db, company, "https://acme.com/careers")
    observe(committed_db, source, five_jobs())
    for day in range(1, 12):
        _, post = observe(committed_db, source, jobs(), at=T0 + timedelta(days=day), complete=complete)
        assert not post["lifecycle"]["counted"] and reason in post["lifecycle"]["skipped_reason"]
    assert all(j.status == JobStatus.ACTIVE and j.missed_fetch_count == 0 for j in all_jobs(committed_db))


def test_failed_ats_fetches_never_close_jobs(committed_db):
    settings = committed_db.settings.model_copy(update={"lifecycle": committed_db.settings.lifecycle.model_copy(
        update={"closure_grace_days": 0, "closure_min_missed_fetches": 2})})
    company = add_company(committed_db)
    source = add_source(committed_db, company, "https://boards.greenhouse.io/acme", "greenhouse", "acme")
    url = get_adapter("greenhouse").build_url("acme")

    def payload(n):
        return {"jobs": [{"id": i, "title": f"Engineer {i}", "absolute_url": f"https://boards.greenhouse.io/acme/jobs/{i}",
                          "location": {"name": "Pune, India"}, "content": f"<p>Role {i}</p>"} for i in range(n)]}

    replies = [(200, payload(5)), (200, payload(4)), (500, "down"), (403, "denied"), (200, {"jobs": []}),
               (200, payload(4))]
    transport = FakeTransport({url: list(replies)})
    client, _, _ = make_client(transport, max_retries=0)
    service = CollectionService(committed_db, client, settings)
    statuses = []
    for _ in replies:
        report = service.run(source_ids=[source])
        statuses.append(report.sources[0].status)
        if report.sources[0].expired:
            break
    assert statuses == ["ok", "ok", "failed", "failed", "ok", "ok"]
    gone = next(j for j in all_jobs(committed_db) if j.title == "Engineer 4")
    assert gone.status == JobStatus.EXPIRED  # only after the 2nd *successful* complete fetch without it
    with committed_db.session() as session:
        expired = session.scalar(select(func.count()).where(JobSourceHistory.change_type == JobChangeType.EXPIRED))
        assert expired == 1


# ------------------------------------------------------------- reprocessing ---
def test_normalize_batches_modes_and_idempotency(committed_db):
    company = add_company(committed_db)
    source = add_source(committed_db, company, "https://acme.com/careers")
    with committed_db.session() as session:  # rows stored before M8 rules existed
        for i in range(5):
            session.add(Job(company_id=company, career_source_id=source, title=f"Sr. Java Developer {i}",
                            normalized_title=f"sr. java developer {i}", source_url=f"https://www.acme.com/c/{i}?utm_source=x",
                            location="Bangalore, India", description_text="Requires 3-5 years of experience.",
                            first_seen_at=T0, last_seen_at=T0))
    service = JobMaintenanceService(committed_db, committed_db.settings)

    report = service.normalize(mode="report", batch_size=10)
    assert report.examined == 5 and report.changed == 5 and report.finished
    assert {"normalized_title", "canonical_url", "city", "country", "experience_min_years",
            "content_hash"} <= set(report.field_changes)
    assert all(j.canonical_url is None for j in all_jobs(committed_db))  # report wrote nothing
    assert service.normalize(mode="dry_run", batch_size=10).changed == 5
    assert all(j.canonical_url is None for j in all_jobs(committed_db))  # dry run rolled back

    partial = service.normalize(mode="apply", batch_size=2, max_batches=1)
    assert partial.examined == 2 and not partial.finished and partial.next_cursor
    rest = service.normalize(mode="apply", batch_size=2, after=uuid.UUID(partial.next_cursor))
    assert rest.examined == 3 and rest.finished
    rows = all_jobs(committed_db)
    assert all(j.normalized_title.startswith("senior java developer") for j in rows)
    assert rows[0].canonical_url.startswith("https://acme.com/c/") and rows[0].city == "Bengaluru"
    assert rows[0].title == "Sr. Java Developer 0" and rows[0].location == "Bangalore, India"  # published kept
    assert service.normalize(mode="apply").changed == 0  # idempotent
    with committed_db.session() as session:
        assert session.scalar(select(func.count()).where(
            JobSourceHistory.change_type == JobChangeType.NORMALIZED)) == 5


def test_dedupe_reprocessing_is_idempotent_and_api(committed_db):
    from job_engine.main import create_app

    company = add_company(committed_db)
    a = add_source(committed_db, company, "https://acme.com/careers")
    with committed_db.session() as session:
        for i, url in enumerate(("https://acme.com/careers/x", "https://acme.recruitee.com/o/x")):
            session.add(Job(company_id=company, career_source_id=a, title="Java Developer",
                            normalized_title="java developer", source_url=url, location="Pune",
                            first_seen_at=T0 + timedelta(hours=i), last_seen_at=T0 + timedelta(hours=i)))
    service = JobMaintenanceService(committed_db, committed_db.settings)
    assert service.dedupe(mode="report").changed == 1 and pairs(committed_db) == []
    assert service.dedupe(mode="apply").changed == 1
    assert service.dedupe(mode="apply").changed == 0

    app = create_app(settings=committed_db.settings, database=committed_db)
    with TestClient(app) as client:
        listed = client.get("/api/jobs/duplicates").json()
        assert listed["total"] == 1 and listed["items"][0]["method"] == "title_location"
        record_id = listed["items"][0]["id"]
        assert client.post(f"/api/jobs/duplicates/{record_id}/resolve", json={"action": "unlink"}).status_code == 409
        ok = client.post(f"/api/jobs/duplicates/{record_id}/resolve", json={"action": "reject", "note": "no"})
        assert ok.json()["status"] == "rejected"
        job_id = listed["items"][0]["job"]["id"]
        history = client.get(f"/api/jobs/{job_id}/history").json()
        assert history["job"]["id"] == job_id
        status = client.get("/api/jobs/maintenance/status").json()
        assert status["duplicates_by_status"] == {"rejected": 1}
        run = client.post("/api/jobs/maintenance/normalize", json={"mode": "report"}).json()
        assert run["examined"] == 2 and run["finished"]
        assert client.get(f"/api/jobs/{uuid.uuid4()}/history").status_code == 404
