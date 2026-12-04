"""M9 candidate profiles and two-stage matching against PostgreSQL (mocked Claude CLI)."""

from __future__ import annotations

import json
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from job_engine.config.settings import ClaudeCliConfig, MatchingConfig, ScoringWeights
from job_engine.matching.claude_cli import (
    ClaudeMalformed,
    ClaudeTimeout,
    ClaudeUnavailable,
    ClaudeUsageLimit,
    CliResponse,
)
from job_engine.models import (
    CandidateProfile,
    CandidateProfileChange,
    Company,
    Job,
    JobMatchResult,
    JobMatchTask,
)
from job_engine.models.enums import (
    JobStatus,
    MatchRecommendation,
    MatchTaskStatus,
    ProfileChangeAction,
    RemoteType,
    ReviewStatus,
)
from job_engine.schemas.candidate import ProfileCreate
from job_engine.services import candidate_profiles as svc
from job_engine.services.matching import MatchingService

pytestmark = pytest.mark.integration
T0 = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
PROFILE = {
    "full_name": "Test Candidate", "email": "test@example.com",
    "preferred_locations": ["Pune, India", "India", "Remote (worldwide)"],
    "total_experience_months": 18, "preferred_job_titles": ["Java Developer", "Backend Engineer"],
    "willing_to_relocate": True, "preferred_employment_types": ["full_time"],
    "work_authorized_countries": ["India"], "requires_visa_sponsorship": True,
    "skills": [{"name": "Java", "is_primary": True}, {"name": "Spring Boot", "is_primary": True},
               {"name": "Hibernate"}, {"name": "SQL"}],
}
JAVA_DESC = "We need Java 17 and Spring Boot. Must have Kafka. Nice to have: Docker. 1-3 years of experience."


class FakeCli:
    """Stands in for ClaudeCli: answers every job key in the prompt unless told otherwise."""

    def __init__(self, available: bool = True):
        self._available = available
        self.prompts: list[str] = []
        self.queue: list = []  # per call: Exception, callable(keys) -> data, or None (default answer)

    def available(self) -> bool:
        return self._available

    @staticmethod
    def keys(prompt: str) -> list[str]:
        return [j["job_key"] for j in json.loads(prompt.split("\n", 1)[1])["jobs"]]

    def run(self, prompt, *, system_prompt, schema=None):
        self.prompts.append(prompt)
        action = self.queue.pop(0) if self.queue else None
        if isinstance(action, Exception):
            raise action
        keys = self.keys(prompt)
        data = action(keys) if callable(action) else {"evaluations": [answer(k) for k in keys]}
        return CliResponse(data, "claude-sonnet-test")


def answer(key: str, **kw) -> dict:
    return {"job_key": key, "core_stack_score": 90, "framework_score": 80, "experience_score": 85,
            "required_skills": ["Java", "Kafka"], "preferred_skills": ["Docker"],
            "missing_required_skills": ["Kafka"], "missing_preferred_skills": ["Docker"],
            "explanation": "Java and Spring Boot match; Kafka is required and missing.", **kw}


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


def make_profile(db, **overrides) -> uuid.UUID:
    with db.session() as session:
        return svc.create_profile(session, ProfileCreate.model_validate({**PROFILE, **overrides})).id


def add_jobs(db, specs: list[dict]) -> list[uuid.UUID]:
    with db.session() as session:
        company = Company(name="Acme", normalized_name="acme", review_status=ReviewStatus.VERIFIED)
        session.add(company)
        session.flush()
        ids = []
        for i, spec in enumerate(specs):
            values = {"title": "Java Developer", "description_text": JAVA_DESC, "city": "Pune",
                      "country": "India", "location": "Pune, India", "remote_type": RemoteType.ONSITE,
                      **spec}
            values.setdefault("normalized_title", values["title"].lower())
            job = Job(company_id=company.id, source_url=f"https://acme.example/jobs/{i}", **values)
            session.add(job)
            session.flush()
            ids.append(job.id)
        return ids


def service(db, cli=None, clock=None, **claude) -> MatchingService:
    settings = db.settings.model_copy(update={"claude": ClaudeCliConfig(**claude)})
    return MatchingService(db, settings, cli=cli or FakeCli(), now=clock or Clock())


def tasks_by_status(db, profile_id) -> dict[str, int]:
    with db.session() as session:
        rows = session.execute(select(JobMatchTask.status, func.count()).where(
            JobMatchTask.candidate_profile_id == profile_id).group_by(JobMatchTask.status)).all()
        return {s.value: n for s, n in rows}


# ---------------------------------------------------------------- profiles
def test_profile_api_crud_and_audit_trail(committed_db):
    from job_engine.main import create_app

    app = create_app(settings=committed_db.settings, database=committed_db)
    with TestClient(app) as client:
        r = client.post("/api/candidates", json=PROFILE)
        assert r.status_code == 201, r.text
        pid = r.json()["id"]
        assert r.json()["experience_years"] == "1.5"
        assert {s["name"] for s in r.json()["skills"]} == {"Java", "Spring Boot", "Hibernate", "SQL"}

        r = client.patch(f"/api/candidates/{pid}", json={"total_experience_months": 20, "email": "new@example.com"})
        assert r.status_code == 200 and r.json()["changed"] == ["email", "total_experience_months"]
        r = client.patch(f"/api/candidates/{pid}", json={"preferred_min_salary": "10"})  # no currency
        assert r.status_code == 422
        r = client.patch(f"/api/candidates/{pid}", json={"preferred_locations": ["Pune, Narnia"]})
        assert r.status_code == 422
        r = client.put(f"/api/candidates/{pid}/skills",
                       json={"skills": [{"name": "Java", "is_primary": True}, {"name": "Kafka"}]})
        assert set(r.json()["changes"]) == {"Kafka", "Spring Boot", "Hibernate", "SQL"}
        skill_id = next(s["skill_id"] for s in r.json()["profile"]["skills"] if s["name"] == "Kafka")
        assert client.delete(f"/api/candidates/{pid}/skills/{skill_id}").status_code == 200
        assert client.post(f"/api/candidates/{pid}/deactivate").json()["changed"] is True
        assert client.get("/api/candidates").json() == []
        assert len(client.get("/api/candidates", params={"include_inactive": True}).json()) == 1

        history = client.get(f"/api/candidates/{pid}/history").json()
        actions = [h["action"] for h in history]
        assert actions.count("created") == 1 and "deactivated" in actions
        assert actions.count("skills_updated") == 2
        update = next(h for h in history if h["action"] == "updated")
        assert update["changes"]["fields"]["total_experience_months"] == {"old": 18, "new": 20}
        assert update["changes"]["fields"]["email"] == {"changed": True}  # value never logged
        assert "new@example.com" not in json.dumps(history)
        assert client.get(f"/api/candidates/{uuid.uuid4()}").status_code == 404


def test_failed_update_changes_nothing(committed_db):
    pid = make_profile(committed_db)
    with committed_db.session() as session:
        profile = svc.get_profile(session, pid)
        with pytest.raises(svc.ValidationError):
            svc.update_profile(session, profile, {"preferred_min_salary": 5, "preferred_max_salary": 1,
                                                  "currency": "INR"})
        session.rollback()
    with committed_db.session() as session:
        assert session.get(CandidateProfile, pid).preferred_min_salary is None
        assert session.scalar(select(func.count()).select_from(CandidateProfileChange)) == 1


def test_import_creates_then_updates(committed_db, tmp_path):
    with committed_db.session() as session:
        profile, summary = svc.import_profile(session, PROFILE)
        pid = profile.id
    assert summary == {"created": True}
    with committed_db.session() as session:
        _, summary = svc.import_profile(session, {**PROFILE, "total_experience_months": 24,
                                                  "skills": PROFILE["skills"][:2]}, profile_id=pid)
    assert summary["fields"] == {"total_experience_months": {"old": 18, "new": 24}}
    assert set(summary["skills"]) == {"Hibernate", "SQL"}
    with committed_db.session() as session:
        actions = session.scalars(select(CandidateProfileChange.action).where(
            CandidateProfileChange.candidate_profile_id == pid)).all()
    assert actions.count(ProfileChangeAction.IMPORTED) == 3


def test_example_profile_file_is_valid():
    path = Path(__file__).resolve().parents[3] / "config" / "candidate_profile.example.json"
    ProfileCreate.model_validate(json.loads(path.read_text(encoding="utf-8")))


# ---------------------------------------------------------------- screening + evaluation
def test_screen_evaluate_and_store(committed_db):
    pid = make_profile(committed_db)
    good, python, senior, berlin = add_jobs(committed_db, [
        {}, {"title": "Python Developer"}, {"title": "Principal Engineer"},
        {"title": "Java Engineer", "city": "Berlin", "country": "Germany", "location": "Berlin",
         "description_text": "Java and Spring Boot. We do not sponsor visas."}])
    cli = FakeCli()
    svc_ = service(committed_db, cli)
    report = svc_.screen(pid)
    assert (report.examined, report.pending, report.excluded) == (4, 1, 3)
    assert report.exclusion_rules == {"stack": 1, "seniority": 1, "sponsorship": 1}

    ev = svc_.evaluate(pid)
    assert (ev.status, ev.evaluated, ev.batches, ev.remaining_pending) == ("completed", 1, 1, 0)
    prompt = cli.prompts[0]
    assert "test@example.com" not in prompt and "Test Candidate" not in prompt  # minimal data
    with committed_db.session() as session:
        r = session.scalar(select(JobMatchResult).where(JobMatchResult.job_id == good))
        assert r.is_latest and r.model_name == "sonnet" and r.prompt_version == "m9-v1"
        assert r.missing_required_skills == ["Kafka"] and r.missing_preferred_skills == ["Docker"]
        details = r.matching_details
        assert details["components"]["location"]["source"] == "rules"
        assert details["components"]["core_stack"]["score"] == 90
        assert details["missing_required_penalty"] == 10
        assert float(r.overall_score) == round(details["weighted_score"] - 10, 1)
        assert details["resolved_model"] == "claude-sonnet-test"
        task = session.scalar(select(JobMatchTask).where(JobMatchTask.job_id == good))
        assert task.status == MatchTaskStatus.COMPLETED and task.match_result_id == r.id
        excluded = session.scalar(select(JobMatchTask).where(JobMatchTask.job_id == berlin))
        assert excluded.exclusion_reasons[0]["rule"] == "sponsorship"
        assert len(r.job_content_hash) == 64 and r.profile_hash == task.profile_hash


def test_cache_and_invalidation(committed_db):
    pid = make_profile(committed_db)
    (job_id,) = add_jobs(committed_db, [{}])
    cli = FakeCli()
    s = service(committed_db, cli)
    s.screen(pid)
    s.evaluate(pid)
    assert len(cli.prompts) == 1

    again = s.screen(pid)  # nothing changed
    assert (again.unchanged, again.pending) == (1, 0)
    assert s.evaluate(pid).status == "nothing_pending" and len(cli.prompts) == 1

    with committed_db.session() as session:  # job description changes -> re-evaluate
        session.get(Job, job_id).description_text = JAVA_DESC + " Also AWS."
    assert s.screen(pid).rescreened == 1
    s.evaluate(pid)
    assert len(cli.prompts) == 2

    with committed_db.session() as session:  # profile changes -> re-evaluate
        svc.update_profile(session, svc.get_profile(session, pid), {"total_experience_months": 30})
    assert s.screen(pid).pending == 1
    s.evaluate(pid)
    assert len(cli.prompts) == 3

    with committed_db.session() as session:  # revert: identical inputs -> cached result reused
        svc.update_profile(session, svc.get_profile(session, pid), {"total_experience_months": 18})
    report = s.screen(pid)
    assert report.cached == 1 and report.pending == 0 and len(cli.prompts) == 3
    with committed_db.session() as session:
        results = session.scalars(select(JobMatchResult).where(JobMatchResult.job_id == job_id)).all()
        assert len(results) == 3 and sum(r.is_latest for r in results) == 1

    other_model = service(committed_db, cli, model="opus")  # model change -> new evaluation
    assert other_model.screen(pid).pending == 1


def test_claude_unavailable_keeps_tasks_pending(committed_db):
    pid = make_profile(committed_db)
    add_jobs(committed_db, [{}, {}])
    s = service(committed_db, FakeCli(available=False))
    s.screen(pid)
    report = s.evaluate(pid)
    assert report.status == "unavailable" and report.remaining_pending == 2
    assert tasks_by_status(committed_db, pid) == {"pending": 2}

    logged_out = FakeCli()
    logged_out.queue = [ClaudeUnavailable("not logged in")]
    report = service(committed_db, logged_out).evaluate(pid)
    assert report.status == "unavailable" and tasks_by_status(committed_db, pid) == {"pending": 2}
    with committed_db.session() as session:
        assert all(t.attempts == 0 for t in session.scalars(select(JobMatchTask)))


def test_usage_limit_pauses_and_resumes(committed_db):
    pid = make_profile(committed_db)
    add_jobs(committed_db, [{}, {}, {}])
    clock, cli = Clock(), FakeCli()
    retry_at = T0 + timedelta(hours=2)
    cli.queue = [ClaudeUsageLimit("limit", retry_at)]
    s = service(committed_db, cli, clock, batch_size=2)
    s.screen(pid)
    report = s.evaluate(pid)
    assert report.status == "usage_limit" and report.retry_at == retry_at and report.evaluated == 0
    with committed_db.session() as session:
        assert {t.next_attempt_at for t in session.scalars(select(JobMatchTask))} == {retry_at}
    assert s.evaluate(pid).status == "nothing_pending"  # still cooling down: no CLI call
    assert len(cli.prompts) == 1
    clock.now = retry_at + timedelta(minutes=1)
    report = s.evaluate(pid)
    assert report.evaluated == 3 and report.batches == 2
    assert tasks_by_status(committed_db, pid) == {"completed": 3}


def test_malformed_output_retries_then_fails(committed_db):
    pid = make_profile(committed_db)
    add_jobs(committed_db, [{}])
    clock, cli = Clock(), FakeCli()
    s = service(committed_db, cli, clock, max_attempts=2, retry_delay_minutes=10)
    s.screen(pid)
    cli.queue = [ClaudeMalformed("answer is not valid JSON")]
    report = s.evaluate(pid)
    assert report.failed_items == 1 and report.gave_up == 0 and report.status == "completed"
    with committed_db.session() as session:
        task = session.scalar(select(JobMatchTask))
        assert task.attempts == 1 and "malformed_output" in task.last_error
        assert task.next_attempt_at == T0 + timedelta(minutes=10)
    clock.now = T0 + timedelta(minutes=11)
    cli.queue = [lambda keys: {"evaluations": [answer(keys[0], core_stack_score=500)]}]
    report = s.evaluate(pid)
    assert report.gave_up == 1
    assert tasks_by_status(committed_db, pid) == {"failed": 1}
    assert s.retry_failed(pid) == 1
    assert s.evaluate(pid).evaluated == 1


def test_partial_batch_and_timeouts(committed_db):
    pid = make_profile(committed_db)
    add_jobs(committed_db, [{}, {}, {}])
    clock, cli = Clock(), FakeCli()
    s = service(committed_db, cli, clock, batch_size=3)
    s.screen(pid)
    cli.queue = [lambda keys: {"evaluations": [answer(keys[0]), answer(keys[1])]}]  # J3 missing
    report = s.evaluate(pid, max_batches=1)
    assert report.evaluated == 2 and report.failed_items == 1
    clock.now = T0 + timedelta(hours=1)
    cli.queue = [ClaudeTimeout("timed out"), ClaudeTimeout("timed out")]
    report = s.evaluate(pid)
    assert report.failed_items == 1 and report.batches == 1  # one pending task, retried later


def test_batching(committed_db):
    pid = make_profile(committed_db)
    add_jobs(committed_db, [{} for _ in range(25)])
    cli = FakeCli()
    s = service(committed_db, cli, batch_size=10, max_batches_per_run=5)
    s.screen(pid)
    report = s.evaluate(pid)
    assert report.batches == 3 and report.evaluated == 25
    assert [len(FakeCli.keys(p)) for p in cli.prompts] == [10, 10, 5]
    limited = FakeCli()
    pid2 = make_profile(committed_db, full_name="Second Candidate")
    s2 = service(committed_db, limited, batch_size=10)
    s2.screen(pid2)
    assert s2.evaluate(pid2, max_batches=1).remaining_pending == 15


def test_stale_task_is_rescreened_before_evaluation(committed_db):
    pid = make_profile(committed_db)
    (job_id,) = add_jobs(committed_db, [{}])
    cli = FakeCli()
    s = service(committed_db, cli)
    s.screen(pid)
    with committed_db.session() as session:
        session.get(Job, job_id).status = JobStatus.EXPIRED
    report = s.evaluate(pid)
    assert report.stale == 1 and report.evaluated == 0 and cli.prompts == []
    assert tasks_by_status(committed_db, pid) == {"excluded": 1}


def test_rescore_with_new_weights(committed_db):
    pid = make_profile(committed_db)
    add_jobs(committed_db, [{}])
    s = service(committed_db)
    s.screen(pid)
    s.evaluate(pid)
    assert s.rescore(pid) == {"examined": 1, "changed": 0}
    heavy = committed_db.settings.model_copy(update={"matching": MatchingConfig(
        weights=ScoringWeights(core_stack=1, framework=0, experience=0, location=0, employment_salary=0),
        missing_required_penalty=0)})
    s2 = MatchingService(committed_db, heavy, cli=FakeCli())
    assert s2.rescore(pid) == {"examined": 1, "changed": 1}
    with committed_db.session() as session:
        r = session.scalar(select(JobMatchResult))
        assert float(r.overall_score) == 90 and r.recommendation == MatchRecommendation.STRONG_MATCH


def test_matching_api(committed_db):
    from job_engine.main import create_app

    pid = make_profile(committed_db)
    job_ids = add_jobs(committed_db, [{}, {"title": "Sales Manager"}])
    app = create_app(settings=committed_db.settings, database=committed_db)
    with TestClient(app) as client:
        app.state.matching = service(committed_db)
        assert client.post(f"/api/matching/{pid}/screen").json()["pending"] == 1
        r = client.post(f"/api/matching/{pid}/evaluate", json={"wait": True})
        assert r.status_code == 202 and r.json()["evaluated"] == 1
        status = client.get(f"/api/matching/{pid}/status").json()
        assert status["tasks"]["completed"] == 1 and status["tasks"]["excluded"] == 1
        results = client.get(f"/api/matching/{pid}/results").json()["items"]
        assert len(results) == 1 and results[0]["job"]["title"] == "Java Developer"
        excluded = client.get(f"/api/matching/{pid}/tasks", params={"status": "excluded"}).json()["items"]
        assert excluded[0]["exclusion_reasons"][0]["rule"] == "title"
        detail = client.get(f"/api/matching/{pid}/jobs/{job_ids[0]}").json()
        assert detail["task"]["status"] == "completed" and len(detail["evaluations"]) == 1
        assert client.post(f"/api/matching/{uuid.uuid4()}/screen").status_code == 404
        r = client.post(f"/api/matching/{pid}/evaluate", json={})
        assert r.status_code == 202 and r.json()["status"] == "started"


def test_collection_does_not_depend_on_matching():
    """Discovery/collection modules must import and run without the matching package."""
    code = ("import sys; sys.path.insert(0, 'backend/src');"
            "import job_engine.services.collection, job_engine.services.career_crawl,"
            " job_engine.services.pipeline;"
            "print(any(m.startswith('job_engine.matching') or m == 'job_engine.services.matching'"
            " for m in sys.modules))")
    root = Path(__file__).resolve().parents[3]
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"
