"""M5 company discovery against the PostgreSQL test database (HTTP faked)."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from job_engine.discovery.github_lists import HiringWithoutWhiteboards
from job_engine.models import (
    Company,
    CompanyCareerSource,
    CompanyDiscoveryRecord,
    Job,
    JobDiscoveryRun,
    SystemExecutionLog,
)
from job_engine.models.enums import CareerSourceType, ReviewStatus, RunStatus
from job_engine.services import company_registry
from job_engine.services.collection import CollectionService
from job_engine.services.company_discovery import CompanyDiscoveryService
from tests.helpers import FakeTransport, fixture_text, make_client

pytestmark = pytest.mark.integration
PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731


def service_for(db, transport: FakeTransport | None = None) -> CompanyDiscoveryService:
    client, _, _ = make_client(transport or FakeTransport(), max_retries=0)
    return CompanyDiscoveryService(db, client, db.settings, resolver=PUBLIC)


def count(db, model) -> int:
    with db.session() as session:
        return session.scalar(select(func.count()).select_from(model))


def companies(db) -> dict[str, Company]:
    with db.session() as session:
        rows = session.scalars(select(Company)).all()
        session.expunge_all()
        return {c.name: c for c in rows}


def html(body: str):
    return (200, body, {"Content-Type": "text/html"})


# --------------------------------------------------------------- CSV import ---
def test_csv_import_dedupes_and_records_provenance(committed_db):
    report = service_for(committed_db).import_csv(
        fixture_text("discovery/companies.csv"), filename="companies.csv")
    counts = report.counts()
    assert report.status == "succeeded" and report.run_id
    assert counts["inserted"] == 4  # Acme, Globex, Initech, Hooli
    assert counts["matched"] == 1  # second Acme row: same domain
    assert counts["invalid"] == 1 and counts["rejected_rows"] == 1  # "Careers", blank name

    found = companies(committed_db)
    assert set(found) == {"Acme Software Pvt. Ltd.", "Globex", "Initech", "Hooli"}
    acme = found["Acme Software Pvt. Ltd."]
    assert acme.website_domain == "acme-software.com" and acme.review_status == ReviewStatus.PENDING_REVIEW
    assert acme.industry == "Software"  # first value kept; second row's differs -> not overwritten
    assert acme.careers_url == "https://acme-software.com/careers"
    assert found["Hooli"].website_domain is None  # linkedin URL is not a company website
    assert found["Initech"].website_domain is None

    with committed_db.session() as session:
        sources = {s.source_url: s for s in session.scalars(select(CompanyCareerSource))}
        assert set(sources) == {"https://boards.greenhouse.io/globex", "https://jobs.lever.co/initech",
                                "https://acme-software.com/careers"}
        assert all(s.review_status == ReviewStatus.PENDING_REVIEW for s in sources.values())
        assert sources["https://acme-software.com/careers"].source_type == CareerSourceType.CAREER_PAGE
        records = session.scalars(select(CompanyDiscoveryRecord)).all()
        assert len(records) == 5 and all(r.discovery_run_id for r in records)
        assert {r.source_name for r in records} == {"csv:companies.csv"}
        run = session.get(JobDiscoveryRun, uuid.UUID(report.run_id))
        assert run.status == RunStatus.SUCCEEDED and run.companies_processed == 6
        assert run.run_type.value == "company_import"
        assert session.scalar(select(func.count()).select_from(SystemExecutionLog)) == 1
    assert count(committed_db, Job) == 0  # discovery never collects jobs

    again = service_for(committed_db).import_csv(
        fixture_text("discovery/companies.csv"), filename="companies.csv")
    assert again.counts().get("inserted", 0) == 0 and again.counts()["matched"] == 5
    assert count(committed_db, Company) == 4
    assert count(committed_db, CompanyDiscoveryRecord) == 5  # same observations not repeated
    assert count(committed_db, CompanyCareerSource) == 3


def test_csv_dry_run_writes_nothing(committed_db):
    report = service_for(committed_db).import_csv(
        fixture_text("discovery/companies.csv"), filename="c.csv", dry_run=True)
    assert report.dry_run and report.run_id is None and report.counts()["inserted"] == 4
    for model in (Company, CompanyCareerSource, CompanyDiscoveryRecord, JobDiscoveryRun):
        assert count(committed_db, model) == 0


def test_mark_verified_and_name_matching(committed_db):
    service = service_for(committed_db)
    service.import_csv("name,website\nUmbrella Corp,umbrella.com\nStark\n", filename="a.csv",
                       mark_verified=True)
    found = companies(committed_db)
    assert found["Umbrella Corp"].review_status == ReviewStatus.VERIFIED

    # name-only record later gains a domain; legal suffix ignored when matching
    report = service.import_csv("name,website\nStark Ltd,stark.com\n", filename="b.csv")
    assert report.items[0]["action"] == "matched"
    assert companies(committed_db)["Stark"].website_domain == "stark.com"

    # same name, different domain: new record flagged as possible duplicate
    report = service.import_csv("name,website\nUmbrella,umbrella.co.uk\n", filename="c.csv",
                                mark_verified=True)
    item = report.items[0]
    assert item["action"] == "inserted" and item["review_status"] == "pending_review"
    with committed_db.session() as session:
        dup = session.scalar(select(Company).where(Company.website_domain == "umbrella.co.uk"))
        assert "Possible duplicate" in dup.review_notes

    # now two companies share the key "umbrella": a name-only row is ambiguous
    report = service.import_csv("name\nUmbrella\n", filename="d.csv")
    assert report.items[0]["action"] == "conflict"


def test_one_failing_candidate_does_not_stop_the_import(committed_db, monkeypatch):
    original = company_registry.record_provenance

    def flaky(session, company_id, **kwargs):
        if kwargs["reference"].endswith("#row3"):
            session.execute(select(func.pg_sleep(0)).where(func.nonexistent_fn()))  # SQL error
        return original(session, company_id, **kwargs)

    monkeypatch.setattr(company_registry, "record_provenance", flaky)
    report = service_for(committed_db).import_csv("name\nAlpha\nBeta\nGamma\n", filename="f.csv")
    actions = [i["action"] for i in report.items]
    assert actions == ["inserted", "failed", "inserted"]
    assert report.status == "partially_succeeded"
    assert set(companies(committed_db)) == {"Alpha", "Gamma"}


# -------------------------------------------------------- public directory ---
def test_directory_run(committed_db):
    transport = FakeTransport({HiringWithoutWhiteboards.url: [(200, fixture_text("discovery/hww_sample.md"))]})
    report = service_for(committed_db, transport).run_directory("hiring-without-whiteboards", limit=50)
    assert report.status == "succeeded"
    assert [i["action"] for i in report.items] == ["inserted", "inserted", "inserted", "invalid"]
    found = companies(committed_db)
    assert found["Acme Robotics"].website_domain == "acmerobotics.com"
    assert found["Acme Robotics"].headquarters_location == "Pune, India / Remote"
    assert found["Bluebird"].website_domain is None
    assert all(c.review_status == ReviewStatus.PENDING_REVIEW for c in found.values())
    with committed_db.session() as session:
        lever = session.scalar(select(CompanyCareerSource).where(
            CompanyCareerSource.board_identifier == "bluebird"))
        assert lever.review_status == ReviewStatus.PENDING_REVIEW and lever.detection_method == "listed_url"


def test_directory_fetch_failure_is_recorded(committed_db):
    report = service_for(committed_db, FakeTransport()).run_directory("hiring-without-whiteboards")
    assert report.status == "failed" and "NotFound" in report.error
    with committed_db.session() as session:
        run = session.scalar(select(JobDiscoveryRun))
        assert run.status == RunStatus.FAILED and run.error_summary


# ------------------------------------------------------- careers detection ---
def add_company(db, name, domain, status=ReviewStatus.VERIFIED, careers_url=None) -> uuid.UUID:
    with db.session() as session:
        company = Company(name=name, normalized_name=name.lower(), website_domain=domain,
                          careers_url=careers_url, review_status=status)
        session.add(company)
        session.flush()
        return company.id


def test_detection_stores_sources_with_review_status(committed_db):
    verified = add_company(committed_db, "Acme", "acme.com")
    pending = add_company(committed_db, "Globex", "globex.io", ReviewStatus.PENDING_REVIEW)
    custom = add_company(committed_db, "Umbrella", "umbrella.com")
    add_company(committed_db, "Nowhere", None)  # no domain, no careers URL: not selected
    transport = FakeTransport({
        "https://acme.com/": [html(fixture_text("discovery/home_with_greenhouse.html"))],
        "https://globex.io/careers": [(301, b"", {"Location": "https://jobs.lever.co/globex"})],
        "https://jobs.lever.co/globex": [html("<html><title>Globex jobs</title></html>")],
        "https://umbrella.com/careers": [html(fixture_text("discovery/careers_custom.html"))],
    })
    service = service_for(committed_db, transport)

    preview = service.detect_careers(dry_run=True)
    assert len(preview.items) == 3 and count(committed_db, CompanyCareerSource) == 0

    report = service.detect_careers()
    statuses = {i["name"]: i["status"] for i in report.items}
    assert statuses == {"Acme": "ats_found", "Globex": "ats_found", "Umbrella": "career_page_found"}
    with committed_db.session() as session:
        by_company = {s.company_id: s for s in session.scalars(select(CompanyCareerSource))}
        assert by_company[verified].review_status == ReviewStatus.VERIFIED  # unambiguous + verified
        assert by_company[verified].board_identifier == "acme"
        assert by_company[pending].review_status == ReviewStatus.PENDING_REVIEW
        assert by_company[custom].source_type == CareerSourceType.CAREER_PAGE
        assert by_company[custom].review_status == ReviewStatus.PENDING_REVIEW
        assert session.get(Company, custom).careers_url == "https://umbrella.com/careers"

    # companies that already have sources are skipped by default
    assert service.detect_careers().items == []

    # collection only picks the verified source of the verified company
    client, _, _ = make_client(FakeTransport())
    collection = CollectionService(committed_db, client, committed_db.settings)
    with committed_db.session() as session:
        selected = collection.select_sources(session)
        assert [s.company_id for s in selected] == [verified]


def test_detection_conflict_never_moves_a_source(committed_db):
    first = add_company(committed_db, "Acme", "acme.com", careers_url="https://jobs.lever.co/shared")
    second = add_company(committed_db, "Acme Clone", "acme-clone.com",
                         careers_url="https://jobs.lever.co/shared")
    report = service_for(committed_db).detect_careers()
    results = {i["company_id"]: i["sources"][0]["status"] for i in report.items}
    assert results == {str(first): "created", str(second): "conflict"}


# --------------------------------------------------------------------- API ---
@pytest.fixture
def api(committed_db):
    from job_engine.main import create_app

    app = create_app(settings=committed_db.settings, database=committed_db)
    with TestClient(app) as client:
        app.state.discovery = service_for(committed_db, FakeTransport({
            "https://acme.com/": [html(fixture_text("discovery/home_with_greenhouse.html"))],
        }))
        yield client


def test_api_company_crud_and_review(api):
    created = api.post("/api/companies", json={"name": "Acme", "website_url": "https://www.acme.com",
                                               "country": "India"})
    assert created.status_code == 201
    body = created.json()
    assert body["review_status"] == "verified" and body["website_domain"] == "acme.com"
    assert body["provenance"][0]["source_name"] == "manual:api"
    company_id = body["id"]

    dup = api.post("/api/companies", json={"name": "ACME Inc", "website_url": "acme.com/about"})
    assert dup.status_code == 409 and dup.json()["detail"]["company_id"] == company_id
    bad = api.post("/api/companies", json={"name": "Hooli", "website_url": "https://linkedin.com/x"})
    assert bad.status_code == 422
    assert api.post("/api/companies", json={"name": "Careers"}).status_code == 422

    other = api.post("/api/companies", json={"name": "Globex", "website_url": "globex.io"}).json()
    conflict = api.patch(f"/api/companies/{other['id']}", json={"website_url": "https://acme.com"})
    assert conflict.status_code == 409

    patched = api.patch(f"/api/companies/{other['id']}",
                        json={"review_status": "rejected", "review_notes": "not hiring", "is_active": False})
    assert patched.status_code == 200
    assert patched.json()["review_status"] == "rejected" and patched.json()["reviewed_at"]

    listing = api.get("/api/companies", params={"q": "acm"}).json()
    assert listing["total"] == 1 and listing["items"][0]["id"] == company_id
    assert api.get("/api/companies", params={"review_status": "rejected"}).json()["total"] == 1
    assert api.get("/api/companies", params={"has_sources": True}).json()["total"] == 0
    assert api.get(f"/api/companies/{uuid.uuid4()}").status_code == 404


def test_api_sources_and_detection(api):
    company_id = api.post("/api/companies", json={"name": "Acme", "website_url": "acme.com"}).json()["id"]
    other_id = api.post("/api/companies", json={"name": "Globex", "website_url": "globex.io"}).json()["id"]

    added = api.post(f"/api/companies/{company_id}/sources",
                     json={"provider": "lever", "board_identifier": "acme"})
    assert added.status_code == 201 and added.json()["review_status"] == "verified"
    source_id = added.json()["id"]
    again = api.post(f"/api/companies/{company_id}/sources", json={"url": "https://jobs.lever.co/acme/x"})
    assert again.json()["result"] == "exists"
    stolen = api.post(f"/api/companies/{other_id}/sources", json={"url": "https://jobs.lever.co/acme"})
    assert stolen.status_code == 409
    assert api.post(f"/api/companies/{company_id}/sources",
                    json={"provider": "lever", "board_identifier": "bad/board"}).status_code == 422
    page = api.post(f"/api/companies/{other_id}/sources", json={"url": "https://globex.io/careers"})
    assert page.json()["source_type"] == "career_page"

    off = api.patch(f"/api/career-sources/{source_id}", json={"is_active": False, "review_status": "pending_review"})
    assert off.json()["is_active"] is False and off.json()["review_status"] == "pending_review"

    detected = api.post(f"/api/companies/{company_id}/detect-careers", params={"dry_run": True}).json()
    assert detected["items"][0]["status"] == "ats_found"
    assert detected["items"][0]["boards"][0]["provider_key"] == "greenhouse"

    sources = api.get("/api/discovery/sources").json()
    assert sources[0]["key"] == "hiring-without-whiteboards"
    assert api.post("/api/discovery/runs", json={"source": "nope"}).status_code == 422


def test_api_csv_import(api):
    response = api.post("/api/companies/import-csv", params={"filename": "list.csv", "dry_run": True},
                        content=fixture_text("discovery/companies.csv").encode(),
                        headers={"Content-Type": "text/csv"})
    assert response.status_code == 200, response.text
    assert response.json()["counts"]["inserted"] == 4 and response.json()["dry_run"] is True
    assert api.get("/api/companies").json()["total"] == 0

    bad = api.post("/api/companies/import-csv", content=b"website\nx.com\n",
                   headers={"Content-Type": "text/csv"})
    assert bad.status_code == 422
    real = api.post("/api/companies/import-csv", params={"filename": "list.csv"},
                    content=fixture_text("discovery/companies.csv").encode(),
                    headers={"Content-Type": "text/csv"}).json()
    runs = api.get("/api/discovery/runs").json()
    assert runs[0]["id"] == real["run_id"] and runs[0]["run_type"] == "company_import"
    assert api.get("/api/collection/runs").json() == []  # company runs are not collection runs
