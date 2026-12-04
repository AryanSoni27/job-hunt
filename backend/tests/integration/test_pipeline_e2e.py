"""M12 end-to-end: the daily pipeline on the PostgreSQL test database with fixture
HTTP (directory list, company sites, Greenhouse board, careers page), a mocked
Claude CLI and a mocked SMTP mailer. No live third-party site is contacted."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from email.message import EmailMessage

import openpyxl
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select

from job_engine.ats import get_adapter
from job_engine.config.settings import EmailCredentials
from job_engine.database.connection import Database
from job_engine.discovery.github_lists import HiringWithoutWhiteboards
from job_engine.models import (
    AtsProvider,
    Company,
    CompanyCareerSource,
    Job,
    JobMatchResult,
    JobMatchTask,
    JobSourceHistory,
    PipelineRun,
    PipelineStageRun,
    Report,
    ReportDelivery,
    SystemExecutionLog,
)
from job_engine.models.enums import (
    CareerSourceType,
    DeliveryStatus,
    MatchTaskStatus,
    ReviewStatus,
    RunStatus,
    StageStatus,
)
from job_engine.pipeline import stages as st
from job_engine.pipeline.runner import (
    DailyPipeline,
    PipelineBusyError,
    PipelineLock,
    PipelineOptions,
    PipelineServices,
    lock_held,
)
from job_engine.reporting.email import EmailSendError
from job_engine.schemas.candidate import ProfileCreate, SkillIn
from job_engine.services import candidate_profiles
from job_engine.services.career_crawl import CareerCrawlService
from job_engine.services.collection import CollectionService
from job_engine.services.company_discovery import CompanyDiscoveryService
from job_engine.services.matching import MatchingService
from tests.helpers import FakeTransport, fixture_text, load_fixture, make_client
from tests.integration.test_matching import FakeCli

pytestmark = pytest.mark.integration
PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731
HTML = {"Content-Type": "text/html"}
CREDS = EmailCredentials(username="me@example.com", password=SecretStr("abcdefghijklmnop"),
                         sender="me@example.com", recipients=("me@example.com",))


class FakeMailer:
    def __init__(self, errors: list[Exception] | None = None) -> None:
        self.sent: list[EmailMessage] = []
        self.errors = list(errors or [])

    def send(self, msg: EmailMessage) -> None:
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append(msg)


def routes() -> dict:
    return {
        HiringWithoutWhiteboards.url: [(200, fixture_text("discovery/hww_sample.md"))],
        get_adapter("greenhouse").build_url("examplecorp"): [(200, load_fixture("ats/greenhouse_board.json"))],
        "https://acme.com/robots.txt": [(404, "")],
        "https://acme.com/careers": [(200, fixture_text("crawler/listing_jsonld.html"), HTML)],
    }


@pytest.fixture
def env(committed_db, tmp_path):
    settings = committed_db.settings.model_copy(update={
        "reports": committed_db.settings.reports.model_copy(update={"output_dir": str(tmp_path / "reports")}),
        "email_credentials": CREDS,
        "pipeline": committed_db.settings.pipeline.model_copy(update={
            "detection_limit": 3, "retry_backoff_seconds": 0, "max_attempts": 2}),
    })
    db = Database(settings, engine=committed_db.engine)
    with db.session() as s:
        gh = s.scalar(select(AtsProvider).where(AtsProvider.normalized_name == "greenhouse"))
        example = Company(name="ExampleCorp", normalized_name="examplecorp", website_domain="example.test",
                          review_status=ReviewStatus.VERIFIED)
        acme = Company(name="Acme", normalized_name="acme", website_domain="acme.com",
                       review_status=ReviewStatus.VERIFIED)
        s.add_all([example, acme])
        s.flush()
        s.add(CompanyCareerSource(company_id=example.id, ats_provider_id=gh.id, board_identifier="examplecorp",
                                  source_type=CareerSourceType.ATS_BOARD, review_status=ReviewStatus.VERIFIED,
                                  source_url="https://boards.greenhouse.io/examplecorp"))
        s.add(CompanyCareerSource(company_id=acme.id, source_type=CareerSourceType.CAREER_PAGE,
                                  source_url="https://acme.com/careers", review_status=ReviewStatus.VERIFIED))
        candidate_profiles.create_profile(s, ProfileCreate(
            full_name="Test Candidate", total_experience_months=36, preferred_job_titles=["Software Engineer"],
            skills=[SkillIn(name="Java", is_primary=True), SkillIn(name="Python")]))
    return db, settings


def build(db, settings, *, cli=None, mailer=None, transport=None, **kw) -> tuple[DailyPipeline, dict]:
    transport = transport or FakeTransport(routes())
    client, _, _ = make_client(transport, max_retries=0)
    fakes = {"cli": cli or FakeCli(), "mailer": mailer or FakeMailer(), "transport": transport, "sleeps": []}
    services = PipelineServices(
        db, settings,
        discovery=lambda: CompanyDiscoveryService(db, client, settings, resolver=PUBLIC),
        collection=lambda: CollectionService(db, client, settings),
        crawler=lambda: CareerCrawlService(db, settings, http=client, resolver=PUBLIC,
                                           renderer_factory=lambda fetcher: None),
        matching=lambda: MatchingService(db, settings, cli=fakes["cli"]),
        mailer=lambda: fakes["mailer"],
    )
    return DailyPipeline(db, settings, services=services, sleep=fakes["sleeps"].append, **kw), fakes


def count(db, model, *where) -> int:
    with db.session() as s:
        return s.scalar(select(func.count()).select_from(model).where(*where)) or 0


def stages(result) -> dict[str, StageStatus]:
    return {r.stage: r.status for r in result.stages}


def test_full_daily_run_end_to_end(env):
    db, settings = env
    pipeline, fakes = build(db, settings)
    result = pipeline.run(trigger="scheduled")

    got = stages(result)
    assert got["search"] == StageStatus.SKIPPED  # disabled by default
    for name in ("discovery", "ats", "crawl", "normalize", "lifecycle", "screening", "report", "email"):
        assert got[name] == StageStatus.SUCCEEDED, (name, [r for r in result.stages if r.stage == name])
    assert got["matching"] in (StageStatus.SUCCEEDED,)
    assert result.status == RunStatus.SUCCEEDED and result.exit_code == 0

    # discovery: directory companies are leads only
    assert count(db, Company, Company.review_status == ReviewStatus.PENDING_REVIEW) > 0
    # collection + crawl persisted jobs with history
    ats_jobs = count(db, Job, Job.company.has(Company.name == "ExampleCorp"))
    crawl_jobs = count(db, Job, Job.company.has(Company.name == "Acme"))
    assert ats_jobs > 0 and crawl_jobs > 0
    assert count(db, JobSourceHistory) >= ats_jobs + crawl_jobs
    # matching: nothing left pending, Claude (mock) was used only for pending tasks
    assert count(db, JobMatchTask, JobMatchTask.status == MatchTaskStatus.PENDING) == 0
    assert fakes["cli"].prompts, "mocked Claude CLI should have evaluated the screened jobs"
    assert count(db, JobMatchResult) > 0
    # report + email
    with db.session() as s:
        report = s.scalars(select(Report)).one()
        path = settings.reports_directory / report.file_path.split("/")[-1]
    wb = openpyxl.load_workbook(path)
    assert "All Jobs" in wb.sheetnames and "Summary" in wb.sheetnames
    assert len(fakes["mailer"].sent) == 1
    (attachment,) = list(fakes["mailer"].sent[0].iter_attachments())
    assert attachment.get_filename() == path.name
    # run summary + stage records + execution log
    with db.session() as s:
        run = s.get(PipelineRun, result.run_id)
        assert run.status == RunStatus.SUCCEEDED and run.trigger == "scheduled" and run.finished_at
        rows = s.scalars(select(PipelineStageRun).where(PipelineStageRun.pipeline_run_id == run.id)
                         .order_by(PipelineStageRun.position)).all()
        assert [r.stage for r in rows][:3] == ["discovery", "search", "ats"] and len(rows) == 10
        ats_row = next(r for r in rows if r.stage == "ats")
        assert ats_row.counts["inserted"] == ats_jobs and ats_row.duration_ms is not None
        assert s.scalar(select(func.count()).select_from(SystemExecutionLog)
                        .where(SystemExecutionLog.component == "pipeline")) == 1


def test_rerun_is_idempotent(env):
    db, settings = env
    first, fakes = build(db, settings)
    first.run()
    jobs = count(db, Job)
    calls = len(fakes["cli"].prompts)

    second, fakes2 = build(db, settings, cli=fakes["cli"], mailer=fakes["mailer"])
    result = second.run()
    by = {r.stage: r for r in result.stages}
    assert count(db, Job) == jobs  # nothing duplicated
    assert by["ats"].counts["inserted"] == 0 and by["ats"].counts["unchanged"] > 0
    assert len(fakes["cli"].prompts) == calls  # no repeated AI work
    assert by["matching"].counts.get("pending") == 0
    assert by["email"].status == StageStatus.SKIPPED and "already sent" in by["email"].message
    assert len(fakes["mailer"].sent) == 1  # no duplicate digest
    assert count(db, ReportDelivery, ReportDelivery.status == DeliveryStatus.SENT) == 1


def test_stage_failure_is_isolated_and_resumable(env):
    db, settings = env

    def broken_ats(ctx):
        raise RuntimeError("adapter exploded")

    pipeline, fakes = build(db, settings, stage_functions={**st.STAGE_FUNCTIONS, "ats": broken_ats})
    result = pipeline.run()
    by = {r.stage: r for r in result.stages}
    assert by["ats"].status == StageStatus.FAILED and by["ats"].attempts == 1  # permanent: not retried
    assert "adapter exploded" in by["ats"].message and "--stages ats" in by["ats"].message
    assert by["crawl"].status == StageStatus.SUCCEEDED and by["report"].status == StageStatus.SUCCEEDED
    assert result.status == RunStatus.PARTIALLY_SUCCEEDED and result.exit_code == 3
    with db.session() as s:
        run = s.get(PipelineRun, result.run_id)
        assert run.status == RunStatus.PARTIALLY_SUCCEEDED and "ats: " in run.message

    # recovery: rerun only the failed stage (+ report); data from the healthy stages is untouched
    fixed, _ = build(db, settings, mailer=fakes["mailer"])
    again = fixed.run(PipelineOptions(stages=["ats", "report", "email"]))
    assert stages(again)["ats"] == StageStatus.SUCCEEDED and again.status == RunStatus.SUCCEEDED
    assert stages(again)["crawl"] == StageStatus.SKIPPED
    assert count(db, Job, Job.company.has(Company.name == "ExampleCorp")) > 0


def test_transient_errors_are_retried_with_a_bound(env):
    db, settings = env
    calls = {"n": 0}

    def flaky_lifecycle(ctx):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("connection reset")
        return st.lifecycle(ctx)

    def always_down(ctx):
        raise TimeoutError("timed out")

    only = PipelineOptions(stages=["lifecycle", "normalize"])
    pipeline, fakes = build(db, settings, stage_functions={**st.STAGE_FUNCTIONS, "lifecycle": flaky_lifecycle,
                                                           "normalize": always_down})
    result = pipeline.run(only)
    by = {r.stage: r for r in result.stages}
    assert by["lifecycle"].status == StageStatus.SUCCEEDED and by["lifecycle"].attempts == 2
    assert by["normalize"].status == StageStatus.FAILED and by["normalize"].attempts == 2  # max_attempts
    assert len(fakes["sleeps"]) == 2


def test_claude_unavailable_keeps_work_pending_and_smtp_failure_keeps_report(env):
    db, settings = env
    mailer = FakeMailer([EmailSendError("SMTP error (TimeoutError): timed out", transient=True)] * 2)
    pipeline, _ = build(db, settings, cli=FakeCli(available=False), mailer=mailer)
    result = pipeline.run()
    by = {r.stage: r for r in result.stages}
    assert by["ats"].status == StageStatus.SUCCEEDED  # collection continues without Claude
    assert by["matching"].status == StageStatus.PARTIAL and "stay pending" in by["matching"].message
    assert count(db, JobMatchTask, JobMatchTask.status == MatchTaskStatus.PENDING) == by["matching"].counts["pending"]
    assert by["email"].status == StageStatus.FAILED and by["email"].attempts == 2  # transient SMTP: retried
    assert result.status == RunStatus.PARTIALLY_SUCCEEDED
    with db.session() as s:
        report = s.scalars(select(Report)).one()
    assert (settings.reports_directory / report.file_path.split("/")[-1]).is_file()  # workbook preserved
    assert count(db, ReportDelivery, ReportDelivery.status == DeliveryStatus.FAILED) == 2


def test_concurrent_runs_are_refused_and_interrupted_runs_recovered(env):
    db, settings = env
    pipeline, _ = build(db, settings)
    with PipelineLock(db):
        assert lock_held(db)
        with pytest.raises(PipelineBusyError):
            pipeline.run(PipelineOptions(stages=["lifecycle"]))
    assert not lock_held(db)

    with db.session() as s:
        stale = PipelineRun(trigger="scheduled", status=RunStatus.RUNNING, started_at=datetime.now(timezone.utc))
        s.add(stale)
        s.flush()
        s.add(PipelineStageRun(pipeline_run_id=stale.id, position=2, stage="ats", status=StageStatus.RUNNING,
                               started_at=stale.started_at))
        stale_id = stale.id
    pipeline.run(PipelineOptions(stages=["lifecycle"]))
    with db.session() as s:
        old = s.get(PipelineRun, stale_id)
        assert old.status == RunStatus.FAILED and "Interrupted" in old.message
        assert old.stages[0].status == StageStatus.FAILED


def test_dry_run_plan_writes_nothing_and_validates_stage_names(env):
    db, settings = env
    pipeline, fakes = build(db, settings)
    plan = {p["stage"]: p for p in pipeline.plan()}
    assert plan["ats"]["action"] == "run" and "1 verified ATS source" in plan["ats"]["detail"]
    assert plan["search"]["action"] == "skip"
    assert plan["screening"]["detail"].startswith("profile: Test Candidate")
    assert count(db, PipelineRun) == 0 and fakes["transport"].calls == []
    with pytest.raises(ValueError, match="unknown stage"):
        pipeline.run(PipelineOptions(stages=["nope"]))


def test_pipeline_api(env):
    from job_engine.main import create_app

    db, settings = env
    pipeline, _ = build(db, settings)
    run = pipeline.run(PipelineOptions(stages=["lifecycle", "report"]))
    with TestClient(create_app(settings=settings, database=db)) as c:
        runs = c.get("/api/pipeline/runs").json()
        assert runs[0]["id"] == str(run.run_id) and len(runs[0]["stages"]) == 10
        assert c.get(f"/api/pipeline/runs/{run.run_id}").json()["status"] == "succeeded"
        assert c.get(f"/api/pipeline/runs/{uuid.uuid4()}").status_code == 404
        status = c.get("/api/pipeline/status").json()
        assert status["running"] is False and status["schedule_time"] == "08:00"
