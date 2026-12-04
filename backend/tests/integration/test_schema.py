"""Constraint, relationship and seed behaviour on real PostgreSQL.

All rows here are throwaway test fixtures inside a rolled-back transaction;
nothing is written permanently.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from job_engine.database.seed import ATS_PROVIDERS, seed_ats_providers
from job_engine.models import (
    AtsProvider,
    CandidateProfile,
    CandidateSkill,
    Company,
    CompanyCareerSource,
    Job,
    JobApplication,
    JobDiscoveryRun,
    JobMatchResult,
    JobSkill,
    JobSourceHistory,
    Skill,
    SystemExecutionLog,
)
from job_engine.models.enums import (
    ApplicationStatus,
    CareerSourceType,
    DiscoveryRunType,
    ExecutionStatus,
    JobChangeType,
    JobStatus,
    MatchRecommendation,
    RemoteType,
    RunStatus,
    SkillCategory,
)

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------- helpers ---
def sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def rejected(session: Session, action: Callable[[], object]) -> IntegrityError:
    """Assert that ``action`` + flush violates a database constraint."""
    with pytest.raises(IntegrityError) as exc_info:
        with session.begin_nested():
            action()
            session.flush()
    return exc_info.value


def add(session: Session, obj):
    session.add(obj)
    session.flush()
    return obj


def make_company(session: Session, name: str = "Test Co", domain: str | None = "test.example"):
    return add(session, Company(name=name, normalized_name=name.lower(), website_domain=domain))


def make_provider(session: Session, name: str = "TestATS") -> AtsProvider:
    return add(session, AtsProvider(name=name, normalized_name=name.lower()))


def make_source(session: Session, company: Company, url: str = "https://example.test/careers"):
    return add(
        session,
        CompanyCareerSource(
            company=company, source_type=CareerSourceType.CAREER_PAGE, source_url=url
        ),
    )


def make_job(session: Session, company: Company, source=None, **overrides) -> Job:
    values = {
        "company": company,
        "career_source": source,
        "title": "Backend Engineer",
        "normalized_title": "backend engineer",
        "source_url": "https://example.test/jobs/1",
    }
    values.update(overrides)
    return add(session, Job(**values))


def make_profile(session: Session) -> CandidateProfile:
    return add(session, CandidateProfile(full_name="Test Candidate"))


def make_skill(session: Session, name: str = "Python") -> Skill:
    return add(
        session,
        Skill(name=name, normalized_name=name.lower(), category=SkillCategory.PROGRAMMING_LANGUAGE),
    )


# ------------------------------------------------------- candidate/skills ---
def test_candidate_skill_mapping(db_session: Session):
    profile = make_profile(db_session)
    python, sql = make_skill(db_session, "Python"), make_skill(db_session, "SQL")
    db_session.add_all(
        [
            CandidateSkill(candidate_profile=profile, skill=python, is_primary=True,
                           experience_months=36),
            CandidateSkill(candidate_profile=profile, skill=sql),
        ]
    )
    db_session.flush()
    db_session.expire_all()

    loaded = db_session.get(CandidateProfile, profile.id)
    assert {cs.skill.name for cs in loaded.skills} == {"Python", "SQL"}
    assert loaded.preferred_locations == []
    assert loaded.remote_preference == "any"
    assert len(python.candidate_skills) == 1


def test_candidate_skill_is_unique_per_profile(db_session: Session):
    profile, skill = make_profile(db_session), make_skill(db_session)
    add(db_session, CandidateSkill(candidate_profile=profile, skill=skill))
    rejected(db_session, lambda: db_session.add(
        CandidateSkill(candidate_profile_id=profile.id, skill_id=skill.id)
    ))


def test_candidate_profile_deletion_removes_only_its_skill_mappings(db_session: Session):
    profile, skill = make_profile(db_session), make_skill(db_session)
    add(db_session, CandidateSkill(candidate_profile=profile, skill=skill))
    db_session.execute(text("DELETE FROM candidate_profiles WHERE id = :id"), {"id": profile.id})
    assert db_session.scalar(select(func.count()).select_from(CandidateSkill)) == 0
    assert db_session.get(Skill, skill.id) is not None


def test_skill_normalized_name_unique(db_session: Session):
    make_skill(db_session, "Python")
    rejected(db_session, lambda: db_session.add(Skill(name="PYTHON", normalized_name="python")))


@pytest.mark.parametrize(
    "bad",
    [
        {"full_name": None},
        {"full_name": "   "},
        {"currency": "usd"},
        {"preferred_min_salary": Decimal(100), "preferred_max_salary": Decimal(50)},
        {"total_experience_months": -1},
        {"preferred_locations": {"not": "a list"}},
    ],
)
def test_candidate_profile_rejects_invalid_data(db_session: Session, bad):
    values = {"full_name": "Valid Name"} | bad
    rejected(db_session, lambda: db_session.add(CandidateProfile(**values)))


def test_enum_check_enforced_by_database(db_session: Session):
    # Raw SQL bypasses the Python enum, proving the CHECK constraint itself works.
    rejected(db_session, lambda: db_session.execute(text(
        "INSERT INTO skills (name, normalized_name, category) VALUES ('X', 'x', 'astrology')"
    )))


# --------------------------------------------------------------- companies ---
def test_company_domain_unique(db_session: Session):
    make_company(db_session, "Acme", "acme.example")
    rejected(db_session, lambda: db_session.add(
        Company(name="Acme Inc", normalized_name="acme inc", website_domain="acme.example")
    ))


def test_same_name_allowed_with_different_domains(db_session: Session):
    make_company(db_session, "Mercury", "mercury.example")
    make_company(db_session, "Mercury", "mercury-two.example")


def test_same_name_without_domain_rejected(db_session: Session):
    make_company(db_session, "Nameless", None)
    rejected(db_session, lambda: db_session.add(
        Company(name="Nameless", normalized_name="nameless")
    ))


def test_domain_must_be_lowercase(db_session: Session):
    rejected(db_session, lambda: db_session.add(
        Company(name="Up", normalized_name="up", website_domain="UP.example")
    ))


# ----------------------------------------------------------- career sources ---
def test_company_career_source_mapping(db_session: Session):
    company, provider = make_company(db_session), make_provider(db_session)
    board = add(db_session, CompanyCareerSource(
        company=company, ats_provider=provider, source_type=CareerSourceType.ATS_BOARD,
        source_url="https://ats.example/testco", board_identifier="testco",
    ))
    page = make_source(db_session, company)
    db_session.expire_all()

    loaded = db_session.get(Company, company.id)
    assert {s.id for s in loaded.career_sources} == {board.id, page.id}
    assert db_session.get(AtsProvider, provider.id).career_sources[0].id == board.id
    assert page.ats_provider is None  # custom page: no ATS


def test_ats_board_requires_provider_and_identifier(db_session: Session):
    company = make_company(db_session)
    rejected(db_session, lambda: db_session.add(CompanyCareerSource(
        company_id=company.id, source_type=CareerSourceType.ATS_BOARD,
        source_url="https://ats.example/x",
    )))


def test_duplicate_sources_rejected(db_session: Session):
    company, provider = make_company(db_session), make_provider(db_session)
    add(db_session, CompanyCareerSource(
        company=company, ats_provider=provider, source_type=CareerSourceType.ATS_BOARD,
        source_url="https://ats.example/testco", board_identifier="testco",
    ))
    # Same provider board under a different URL spelling.
    rejected(db_session, lambda: db_session.add(CompanyCareerSource(
        company_id=company.id, ats_provider_id=provider.id,
        source_type=CareerSourceType.ATS_BOARD,
        source_url="https://ats.example/testco?lang=en", board_identifier="testco",
    )))
    # Same URL twice.
    rejected(db_session, lambda: db_session.add(CompanyCareerSource(
        company_id=company.id, source_type=CareerSourceType.CAREER_PAGE,
        source_url="https://ats.example/testco",
    )))


def test_company_with_sources_cannot_be_deleted(db_session: Session):
    company = make_company(db_session)
    make_source(db_session, company)
    rejected(db_session, lambda: db_session.execute(
        text("DELETE FROM companies WHERE id = :id"), {"id": company.id}
    ))


# --------------------------------------------------------------------- jobs ---
def test_job_company_and_source_mapping(db_session: Session):
    company = make_company(db_session)
    source = make_source(db_session, company)
    job = make_job(db_session, company, source, external_job_id="42",
                   remote_type=RemoteType.REMOTE, raw_data={"provider": "x"})
    db_session.expire_all()

    loaded = db_session.get(Job, job.id)
    assert loaded.company.id == company.id
    assert loaded.career_source.id == source.id
    assert loaded.status == JobStatus.ACTIVE
    assert loaded.is_remote is True  # generated by PostgreSQL
    assert loaded.first_seen_at.tzinfo is not None
    assert [j.id for j in db_session.get(Company, company.id).jobs] == [job.id]


def test_job_external_id_unique_per_source(db_session: Session):
    company = make_company(db_session)
    s1 = make_source(db_session, company, "https://example.test/a")
    s2 = make_source(db_session, company, "https://example.test/b")
    make_job(db_session, company, s1, external_job_id="42")
    make_job(db_session, company, s2, external_job_id="42", source_url="https://x.test/2")
    rejected(db_session, lambda: make_job(
        db_session, company, s1, external_job_id="42", source_url="https://x.test/3"
    ))


def test_jobs_without_external_id_unique_by_url_within_source(db_session: Session):
    company = make_company(db_session)
    source = make_source(db_session, company)
    make_job(db_session, company, source, source_url="https://x.test/job")
    make_job(db_session, company, source, source_url="https://x.test/other")
    rejected(db_session, lambda: make_job(db_session, company, source,
                                          source_url="https://x.test/job"))


@pytest.mark.parametrize(
    "bad",
    [
        {"title": None},
        {"title": " "},
        {"salary_min": Decimal(200), "salary_max": Decimal(100)},
        {"salary_currency": "us$"},
        {"experience_min_years": Decimal(5), "experience_max_years": Decimal(2)},
        {"content_hash": "not-a-hash"},
    ],
)
def test_job_rejects_invalid_data(db_session: Session, bad):
    company = make_company(db_session)
    rejected(db_session, lambda: make_job(db_session, company, **bad))


def test_job_status_check_enforced(db_session: Session):
    company = make_company(db_session)
    job = make_job(db_session, company)
    rejected(db_session, lambda: db_session.execute(
        text("UPDATE jobs SET status = 'deleted' WHERE id = :id"), {"id": job.id}
    ))


def test_job_skills_mapping_and_cascade(db_session: Session):
    company, skill = make_company(db_session), make_skill(db_session)
    job = make_job(db_session, company)
    add(db_session, JobSkill(job=job, skill=skill, is_required=True,
                             confidence_score=Decimal("0.875")))
    rejected(db_session, lambda: db_session.add(JobSkill(job_id=job.id, skill_id=skill.id)))
    rejected(db_session, lambda: db_session.add(
        JobSkill(job_id=job.id, skill_id=make_skill(db_session, "Go").id,
                 confidence_score=Decimal("1.5"))
    ))
    db_session.execute(text("DELETE FROM jobs WHERE id = :id"), {"id": job.id})
    assert db_session.scalar(select(func.count()).select_from(JobSkill)) == 0
    # Skills in use by a job cannot be deleted.
    job2 = make_job(db_session, company, source_url="https://x.test/2")
    add(db_session, JobSkill(job=job2, skill=skill))
    rejected(db_session, lambda: db_session.execute(
        text("DELETE FROM skills WHERE id = :id"), {"id": skill.id}
    ))


def test_updated_at_trigger_overrides_raw_sql(db_session: Session):
    company = make_company(db_session)
    db_session.execute(
        text("UPDATE companies SET industry = 'x', updated_at = '2000-01-01' WHERE id = :id"),
        {"id": company.id},
    )
    updated = db_session.scalar(text("SELECT updated_at FROM companies WHERE id = :id"),
                                {"id": company.id})
    assert updated.year != 2000


# ----------------------------------------------------------------- history ---
def test_job_history_and_discovery_run(db_session: Session):
    company = make_company(db_session)
    job = make_job(db_session, company)
    run = add(db_session, JobDiscoveryRun(run_type=DiscoveryRunType.MANUAL, jobs_discovered=1,
                                          run_metadata={"trigger": "test"}))
    now = datetime.now(timezone.utc)
    db_session.add_all([
        JobSourceHistory(job=job, discovery_run=run, change_type=JobChangeType.CREATED,
                         new_values={"title": "Backend Engineer"}, content_hash=sha("v1"),
                         discovered_at=now),
        JobSourceHistory(job=job, discovery_run=run, change_type=JobChangeType.UPDATED,
                         previous_values={"title": "Backend Engineer"},
                         new_values={"title": "Senior Backend Engineer"},
                         content_hash=sha("v2"), discovered_at=now + timedelta(hours=1)),
    ])
    db_session.flush()
    db_session.expire_all()

    loaded = db_session.get(Job, job.id)
    assert [h.change_type for h in loaded.history] == ["created", "updated"]
    assert all(isinstance(h.id, int) for h in loaded.history)  # BIGINT identity
    assert db_session.get(JobDiscoveryRun, run.id).status == RunStatus.RUNNING

    # Job with history is protected from deletion.
    rejected(db_session, lambda: db_session.execute(
        text("DELETE FROM jobs WHERE id = :id"), {"id": job.id}
    ))
    # Deleting a run keeps history, unlinked.
    db_session.execute(text("DELETE FROM job_discovery_runs WHERE id = :id"), {"id": run.id})
    remaining = db_session.scalars(
        select(JobSourceHistory.discovery_run_id).where(JobSourceHistory.job_id == job.id)
    ).all()
    assert remaining == [None, None]


def test_discovery_run_rejects_negative_counters(db_session: Session):
    rejected(db_session, lambda: db_session.add(
        JobDiscoveryRun(run_type=DiscoveryRunType.MANUAL, jobs_failed=-1)
    ))


# ---------------------------------------------------------------- matching ---
def _match(profile, job, **overrides) -> JobMatchResult:
    values = {
        "candidate_profile": profile, "job": job,
        "overall_score": Decimal("82.50"), "skill_score": Decimal(90),
        "recommendation": MatchRecommendation.GOOD_MATCH,
        "job_content_hash": sha("job-v1"), "profile_hash": sha("profile-v1"),
        "model_name": "test-model", "prompt_version": "v1",
        "missing_required_skills": ["Kubernetes"],
    }
    values.update(overrides)
    return JobMatchResult(**values)


def test_match_results_store_and_keep_history(db_session: Session):
    profile, company = make_profile(db_session), make_company(db_session)
    job = make_job(db_session, company)
    first = add(db_session, _match(profile, job))

    # Identical inputs cannot be evaluated twice.
    rejected(db_session, lambda: db_session.add(_match(profile, job, is_latest=False)))
    # Only one "latest" per candidate/job.
    rejected(db_session, lambda: db_session.add(_match(profile, job, prompt_version="v2")))

    # Re-evaluation after a prompt change: retire old, insert new.
    first.is_latest = False
    db_session.flush()
    second = add(db_session, _match(profile, job, prompt_version="v2",
                                    overall_score=Decimal(70)))
    db_session.expire_all()

    results = db_session.get(CandidateProfile, profile.id).match_results
    assert {r.id for r in results} == {first.id, second.id}
    latest = [r for r in results if r.is_latest]
    assert [r.prompt_version for r in latest] == ["v2"]
    assert db_session.get(JobMatchResult, first.id).missing_required_skills == ["Kubernetes"]


def test_match_score_range_enforced(db_session: Session):
    profile, company = make_profile(db_session), make_company(db_session)
    job = make_job(db_session, company)
    rejected(db_session, lambda: db_session.add(
        _match(profile, job, overall_score=Decimal("100.01"))
    ))


def test_job_with_matches_cannot_be_deleted(db_session: Session):
    profile, company = make_profile(db_session), make_company(db_session)
    job = make_job(db_session, company)
    add(db_session, _match(profile, job))
    rejected(db_session, lambda: db_session.execute(
        text("DELETE FROM jobs WHERE id = :id"), {"id": job.id}
    ))


# ------------------------------------------------------------ applications ---
def test_application_tracking(db_session: Session):
    profile, company = make_profile(db_session), make_company(db_session)
    job = make_job(db_session, company)
    application = add(db_session, JobApplication(candidate_profile=profile, job=job))
    assert application.application_status == ApplicationStatus.SAVED

    application.application_status = ApplicationStatus.APPLIED
    application.applied_at = datetime.now(timezone.utc)
    application.notes = "Referred by a friend"
    db_session.flush()
    db_session.expire_all()

    assert db_session.get(Job, job.id).applications[0].application_status == "applied"
    assert db_session.get(CandidateProfile, profile.id).applications[0].id == application.id


def test_application_rules(db_session: Session):
    profile, company = make_profile(db_session), make_company(db_session)
    job = make_job(db_session, company)
    # Status beyond "saved" needs applied_at.
    rejected(db_session, lambda: db_session.add(JobApplication(
        candidate_profile_id=profile.id, job_id=job.id,
        application_status=ApplicationStatus.INTERVIEW,
    )))
    add(db_session, JobApplication(candidate_profile=profile, job=job))
    # One application per candidate per job.
    rejected(db_session, lambda: db_session.add(
        JobApplication(candidate_profile_id=profile.id, job_id=job.id)
    ))
    # Applications protect the profile from deletion.
    rejected(db_session, lambda: db_session.execute(
        text("DELETE FROM candidate_profiles WHERE id = :id"), {"id": profile.id}
    ))


# ---------------------------------------------------------- execution logs ---
def test_execution_log_stored_with_redaction(db_session: Session):
    log = add(db_session, SystemExecutionLog(
        component="discovery", operation="fetch_source", status=ExecutionStatus.FAILED,
        duration_ms=1200, records_processed=0,
        error_message="auth failed for postgresql://app:hunter2@db/x",
        log_metadata={"source": "test"},
    ))
    db_session.expire_all()
    stored = db_session.get(SystemExecutionLog, log.id)
    assert isinstance(stored.id, int)
    assert "hunter2" not in stored.error_message
    assert stored.log_metadata == {"source": "test"}
    rejected(db_session, lambda: db_session.add(SystemExecutionLog(
        component="c", operation="o", status=ExecutionStatus.SUCCEEDED, duration_ms=-5
    )))


# --------------------------------------------------------------------- seed ---
def test_seed_is_idempotent(db_session: Session):
    first = seed_ats_providers(db_session)
    assert first.inserted == len(ATS_PROVIDERS) == first.total

    db_session.execute(text("UPDATE ats_providers SET is_active = false WHERE name = 'Workday'"))
    second = seed_ats_providers(db_session)
    assert second.inserted == 0
    assert second.total == len(ATS_PROVIDERS)

    names = db_session.scalars(select(AtsProvider.normalized_name)).all()
    assert len(names) == len(set(names))
    workday = db_session.scalar(select(AtsProvider).where(AtsProvider.name == "Workday"))
    assert workday.is_active is False  # local deactivation survives re-seeding


def test_seed_inserts_no_business_data(db_session: Session):
    seed_ats_providers(db_session)
    for model in (Company, Job, CandidateProfile, JobMatchResult, JobApplication, Skill):
        assert db_session.scalar(select(func.count()).select_from(model)) == 0
