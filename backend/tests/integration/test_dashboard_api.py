"""M10 dashboard endpoints: job browsing, facets, detail, overview, analytics,
history, ATS providers, applications and safe settings."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from job_engine.models import (
    AtsProvider,
    Company,
    CompanyCareerSource,
    Job,
    JobMatchResult,
    JobSourceHistory,
)
from job_engine.models.enums import (
    CareerSourceType,
    EmploymentType,
    JobChangeType,
    JobStatus,
    MatchRecommendation,
    RemoteType,
    ReviewStatus,
)
from job_engine.schemas.candidate import ProfileCreate
from job_engine.services import candidate_profiles

pytestmark = pytest.mark.integration
NOW = datetime.now(timezone.utc)
HASH = "a" * 64


@pytest.fixture
def seeded(committed_db):
    with committed_db.session() as s:
        gh = s.scalar(select(AtsProvider).where(AtsProvider.normalized_name == "greenhouse"))
        acme = Company(name="Acme", normalized_name="acme", review_status=ReviewStatus.VERIFIED)
        beta = Company(name="Beta_Labs", normalized_name="beta labs")
        s.add_all([acme, beta])
        s.flush()
        src = CompanyCareerSource(company_id=acme.id, ats_provider_id=gh.id, board_identifier="acme",
                                  source_type=CareerSourceType.ATS_BOARD, source_url="https://boards.greenhouse.io/acme",
                                  review_status=ReviewStatus.VERIFIED, last_successful_fetch_at=NOW)
        page = CompanyCareerSource(company_id=beta.id, source_type=CareerSourceType.CAREER_PAGE,
                                   source_url="https://beta.example/careers", review_status=ReviewStatus.VERIFIED,
                                   last_error="HTTP 500")
        s.add_all([src, page])
        s.flush()

        def job(title, source, company, **kw):
            j = Job(company_id=company.id, career_source_id=source.id, title=title, normalized_title=title.lower(),
                    source_url=f"https://x.example/{uuid.uuid4()}", **kw)
            s.add(j)
            s.flush()
            return j

        java = job("Java Developer", src, acme, country="India", city="Pune", location="Pune, India",
                   remote_type=RemoteType.ONSITE, employment_type=EmploymentType.FULL_TIME,
                   experience_min_years=Decimal(1), experience_max_years=Decimal(3),
                   description_text="Java and Spring Boot.", application_url="https://acme.example/apply/1")
        remote = job("Backend Engineer", src, acme, remote_type=RemoteType.REMOTE, experience_min_years=Decimal(5),
                     description_text="Our stack: Kotlin, Spring   Boot and JavaScript (C++ a plus).")
        old = job("Old Role", page, beta, status=JobStatus.EXPIRED, closed_at=NOW)
        old.first_seen_at = NOW - timedelta(days=40)
        s.add(JobSourceHistory(job_id=java.id, change_type=JobChangeType.CREATED, new_values={"title": java.title}))
        s.add(JobSourceHistory(job_id=old.id, change_type=JobChangeType.EXPIRED, new_values={"status": "expired"}))
        profile = candidate_profiles.create_profile(s, ProfileCreate(full_name="Test Candidate"))
        s.add(JobMatchResult(candidate_profile_id=profile.id, job_id=java.id, overall_score=Decimal("82.5"),
                             recommendation=MatchRecommendation.STRONG_MATCH, explanation="Good fit.",
                             job_content_hash=HASH, profile_hash=HASH, model_name="sonnet",
                             prompt_version="m9-v1", matching_details={}))
        ids = {"java": java.id, "remote": remote.id, "old": old.id, "acme": acme.id, "profile": profile.id}
    return committed_db, ids


@pytest.fixture
def client(seeded):
    from job_engine.main import create_app

    db, ids = seeded
    app = create_app(settings=db.settings, database=db)
    with TestClient(app) as c:
        yield c, ids


def titles(resp) -> list[str]:
    assert resp.status_code == 200, resp.text
    return [i["title"] for i in resp.json()["items"]]


def test_job_search_matches_whole_words_in_descriptions(client):
    c, _ = client
    assert titles(c.get("/api/jobs", params={"q": "kotlin"})) == ["Backend Engineer"]
    assert titles(c.get("/api/jobs", params={"q": "kotlin", "search_description": "false"})) == []
    assert titles(c.get("/api/jobs", params={"q": "java"})) == ["Java Developer"]  # not "JavaScript"
    assert titles(c.get("/api/jobs", params={"q": "javascript"})) == ["Backend Engineer"]
    assert set(titles(c.get("/api/jobs", params={"q": "spring boot"}))) == {"Java Developer", "Backend Engineer"}
    assert titles(c.get("/api/jobs", params={"q": "c++"})) == ["Backend Engineer"]  # punctuation is literal
    assert titles(c.get("/api/jobs", params={"q": "spr"})) == []  # whole words only in descriptions
    assert c.get("/api/jobs", params={"q": "(java]"}).status_code == 200  # regex syntax is escaped


def test_job_list_filters_sort_and_pagination(client):
    c, ids = client
    assert titles(c.get("/api/jobs")) == ["Backend Engineer", "Java Developer"] or \
        set(titles(c.get("/api/jobs"))) == {"Backend Engineer", "Java Developer"}
    assert titles(c.get("/api/jobs", params={"q": "acme", "sort": "title", "order": "asc"})) == \
        ["Backend Engineer", "Java Developer"]
    assert titles(c.get("/api/jobs", params={"q": "100%"})) == []  # wildcards are escaped
    assert titles(c.get("/api/jobs", params={"country": "India"})) == ["Java Developer"]
    assert titles(c.get("/api/jobs", params={"country": "unknown"})) == ["Backend Engineer"]
    assert titles(c.get("/api/jobs", params={"remote_type": "remote"})) == ["Backend Engineer"]
    assert titles(c.get("/api/jobs", params={"max_experience": 2})) == ["Java Developer"]
    assert titles(c.get("/api/jobs", params={"provider": "greenhouse", "min_score": 80})) == ["Java Developer"]
    assert titles(c.get("/api/jobs", params={"status": "expired"})) == ["Old Role"]
    assert titles(c.get("/api/jobs", params={"provider": "career_page", "status": "all"})) == ["Old Role"]
    assert titles(c.get("/api/jobs", params={"status": "all", "first_seen_days": 7, "sort": "score"}))[0] == \
        "Java Developer"
    page = c.get("/api/jobs", params={"limit": 1, "offset": 1}).json()
    assert page["total"] == 2 and len(page["items"]) == 1
    item = c.get("/api/jobs", params={"q": "java"}).json()["items"][0]
    assert item["match"] == {"score": 82.5, "recommendation": "strong_match"}
    assert item["source"]["provider"] == "Greenhouse" and item["salary"] is None
    assert c.get("/api/jobs", params={"limit": 500}).status_code == 422
    assert c.get("/api/jobs", params={"sort": "salary"}).status_code == 422


def test_facets_and_detail(client):
    c, ids = client
    facets = c.get("/api/jobs/facets").json()
    assert {f["value"] for f in facets["countries"]} == {"India", "unknown"}
    assert facets["providers"] == [{"value": "greenhouse", "label": "Greenhouse", "count": 2}]
    detail = c.get(f"/api/jobs/{ids['java']}").json()
    assert detail["description_text"] == "Java and Spring Boot."
    assert detail["application_url"] == "https://acme.example/apply/1"
    assert detail["match"]["overall_score"] == 82.5 and detail["career_source"]["type"] == "ats_board"
    assert detail["history"][0]["change_type"] == "created" and detail["application"] is None
    assert c.get(f"/api/jobs/{uuid.uuid4()}").status_code == 404
    assert c.get("/api/jobs/duplicates").status_code == 200  # not shadowed by /jobs/{job_id}


def test_overview_analytics_history_providers(client):
    c, ids = client
    ov = c.get("/api/overview").json()
    assert ov["jobs"]["active"] == 2 and ov["jobs"]["expired"] == 1 and ov["jobs"]["new_7d"] == 2
    assert ov["sources"]["failing"] == 1 and ov["sources"]["healthy"] == 1
    assert ov["best_matches"][0]["title"] == "Java Developer"
    assert ov["profile"]["full_name"] == "Test Candidate"
    an = c.get("/api/analytics", params={"days": 7}).json()
    assert len(an["series"]) == 7 and an["series"][-1]["discovered"] == 2 and an["series"][-1]["expired"] == 1
    assert {"label": "India", "count": 1} in an["by_country"]
    assert an["match_recommendations"] == [{"label": "strong_match", "count": 1}]
    assert an["score_histogram"][8] == {"label": "80-89", "count": 1}
    hist = c.get("/api/history", params={"change_type": "expired"}).json()
    assert hist["total"] == 1 and hist["items"][0]["job"]["title"] == "Old Role"
    providers = {p["key"]: p for p in c.get("/api/ats-providers").json()}
    assert providers["greenhouse"]["sources_verified_active"] == 1 and providers["greenhouse"]["active_jobs"] == 2
    assert providers["greenhouse"]["support_level"] == "supported"
    companies = c.get("/api/companies", params={"q": "acme"}).json()["items"]
    assert companies[0]["source_count"] == 1 and companies[0]["active_jobs"] == 2


def test_applications_tracking(client):
    c, ids = client
    r = c.post("/api/applications", json={"job_id": str(ids["java"])})
    assert r.status_code == 201 and r.json()["status"] == "saved"
    app_id = r.json()["id"]
    assert c.post("/api/applications", json={"job_id": str(ids["java"])}).status_code == 409
    assert c.patch(f"/api/applications/{app_id}", json={"status": "applied"}).status_code == 422  # date needed
    r = c.patch(f"/api/applications/{app_id}", json={"status": "applied", "applied_at": NOW.isoformat(),
                                                     "notes": "Referred by a friend"})
    assert r.status_code == 200 and r.json()["status"] == "applied"
    listed = c.get("/api/applications").json()
    assert listed["counts"]["applied"] == 1 and listed["items"][0]["job"]["title"] == "Java Developer"
    assert c.post("/api/applications", json={"job_id": str(uuid.uuid4())}).status_code == 422
    assert c.post("/api/applications", json={"job_id": str(ids["remote"]), "status": "interview"}).status_code == 422
    assert c.get(f"/api/jobs/{ids['java']}").json()["application"]["status"] == "applied"


def test_public_settings_hide_secrets(client):
    c, _ = client
    body = c.get("/api/settings/public").json()
    text = str(body).lower()
    assert "password" not in text and "postgresql" not in text and "database_url" not in text
    assert body["matching"]["weights"]["core_stack"] == 30
    assert "command" not in body["claude"] and "available" in body["claude"]
