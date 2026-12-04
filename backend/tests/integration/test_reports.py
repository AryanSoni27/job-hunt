"""M11 integration: report generation from PostgreSQL, delivery records, duplicate
guard, failure handling and the /api/reports endpoints (SMTP always mocked)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from email.message import EmailMessage

import openpyxl
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select

from job_engine.config.settings import EmailCredentials
from job_engine.database.connection import Database
from job_engine.models import (
    AtsProvider,
    Company,
    CompanyCareerSource,
    Job,
    JobApplication,
    JobMatchResult,
    Report,
    ReportDelivery,
    SystemExecutionLog,
)
from job_engine.models.enums import (
    ApplicationStatus,
    CareerSourceType,
    DeliveryStatus,
    JobStatus,
    MatchRecommendation,
    RemoteType,
    ReportStatus,
    ReviewStatus,
)
from job_engine.reporting.email import EmailSendError
from job_engine.schemas.candidate import ProfileCreate
from job_engine.services import candidate_profiles
from job_engine.services import reports as svc

pytestmark = pytest.mark.integration
NOW = datetime.now(timezone.utc)
HASH = "a" * 64
APP_PASSWORD = "abcdefghijklmnop"
CREDS = EmailCredentials(username="me@example.com", password=SecretStr(APP_PASSWORD), sender="me@example.com",
                         recipients=("me@example.com",))


class FakeMailer:
    def __init__(self, error: Exception | None = None) -> None:
        self.sent: list[EmailMessage] = []
        self.error = error

    def send(self, msg: EmailMessage) -> None:
        if self.error:
            raise self.error
        self.sent.append(msg)


@pytest.fixture
def env(committed_db, tmp_path):
    reports_dir = tmp_path / "reports"
    settings = committed_db.settings.model_copy(update={
        "reports": committed_db.settings.reports.model_copy(update={"output_dir": str(reports_dir)}),
        "email_credentials": CREDS,
    })
    db = Database(settings, engine=committed_db.engine)
    with db.session() as s:
        gh = s.scalar(select(AtsProvider).where(AtsProvider.normalized_name == "greenhouse"))
        acme = Company(name="Acme", normalized_name="acme", review_status=ReviewStatus.VERIFIED,
                       website_url="https://acme.example")
        s.add(acme)
        s.flush()
        src = CompanyCareerSource(company_id=acme.id, ats_provider_id=gh.id, board_identifier="acme",
                                  source_type=CareerSourceType.ATS_BOARD, source_url="https://boards.greenhouse.io/acme",
                                  review_status=ReviewStatus.VERIFIED, last_error="HTTP 503 from board")
        s.add(src)
        s.flush()

        def job(title, **kw):
            j = Job(company_id=acme.id, career_source_id=src.id, title=title, normalized_title=title.lower(),
                    source_url=f"https://boards.greenhouse.io/acme/jobs/{uuid.uuid4()}", **kw)
            s.add(j)
            s.flush()
            return j

        java = job("Java Developer", location="Pune, India", country="India", remote_type=RemoteType.ONSITE,
                   experience_min_years=Decimal(2), application_url="https://acme.example/apply/1")
        evil = job("=HYPERLINK(\"http://evil.example\",\"click\")", remote_type=RemoteType.REMOTE)
        old = job("Old Role", status=JobStatus.EXPIRED, closed_at=NOW - timedelta(days=2))
        old.first_seen_at = NOW - timedelta(days=60)
        profile = candidate_profiles.create_profile(s, ProfileCreate(full_name="Test Candidate"))
        s.add(JobMatchResult(candidate_profile_id=profile.id, job_id=java.id, overall_score=Decimal("82.5"),
                             recommendation=MatchRecommendation.STRONG_MATCH, explanation="Strong Java fit.",
                             missing_required_skills=["Kafka"], job_content_hash=HASH, profile_hash=HASH,
                             model_name="sonnet", prompt_version="m9-v1", matching_details={}))
        s.add(JobApplication(candidate_profile_id=profile.id, job_id=java.id,
                             application_status=ApplicationStatus.APPLIED, applied_at=NOW, notes="=1+1 referral"))
        ids = {"java": java.id, "evil": evil.id, "old": old.id}
    return db, settings, ids


def _rows(ws) -> list[tuple]:
    return list(ws.iter_rows(values_only=True))


def test_generate_workbook_from_database(env):
    db, settings, _ = env
    with db.session() as s:
        gen = svc.generate(s, settings)
        report_id = gen.report.id
    assert gen.status == "generated" and gen.file_path.is_file()
    assert gen.file_path.parent == settings.reports_directory and gen.file_path.name.startswith("job_report_")
    assert gen.sheet_rows == {"Top Matches": 1, "New Jobs": 2, "All Jobs": 2, "Companies": 1, "Closed Jobs": 1,
                              "Applications": 1}

    wb = openpyxl.load_workbook(gen.file_path)
    assert wb.sheetnames == ["Summary", "Top Matches", "New Jobs", "All Jobs", "Companies", "Closed Jobs",
                             "Applications"]
    top = _rows(wb["Top Matches"])
    header = top[0]
    row = dict(zip(header, top[1], strict=True))
    assert row["Match score"] == 82.5 and row["Recommendation"] == "strong_match"
    assert row["Job title"] == "Java Developer" and row["Company"] == "Acme" and row["Location"] == "Pune, India"
    assert row["Exp. min (yrs)"] == 2 and row["Exp. max (yrs)"] is None  # not stated -> empty
    assert row["Salary min"] is None and row["Currency"] is None
    assert row["Application URL"] == "https://acme.example/apply/1" and row["Missing required skills"] == "Kafka"
    assert wb["Top Matches"]["A1"].font.bold and wb["Top Matches"].freeze_panes == "A2"

    all_jobs = _rows(wb["All Jobs"])
    titles = {r[all_jobs[0].index("Job title")] for r in all_jobs[1:]}
    assert "'=HYPERLINK(\"http://evil.example\",\"click\")" in titles  # escaped, not a formula
    assert all(c.data_type != "f" for ws in wb for r in ws.iter_rows() for c in r)
    assert "Old Role" not in titles
    closed = _rows(wb["Closed Jobs"])
    assert closed[1][closed[0].index("Job title")] == "Old Role" and closed[1][0] == "expired"
    apps = _rows(wb["Applications"])
    assert apps[1][0] == "applied" and apps[1][apps[0].index("Notes")] == "'=1+1 referral"

    with db.session() as s:
        report = s.get(Report, report_id)
        assert report.status == ReportStatus.GENERATED and report.file_size_bytes == gen.file_path.stat().st_size
        assert report.summary["new_jobs"] == 2 and report.summary["high_matches"] == 1
        assert report.summary["failures"]["failing_sources"] == 1
        assert s.scalar(select(func.count()).select_from(SystemExecutionLog)
                        .where(SystemExecutionLog.component == "reports")) == 1


def test_reports_are_never_overwritten_and_dry_run_writes_nothing(env):
    db, settings, _ = env
    with db.session() as s:
        dry = svc.generate(s, settings, dry_run=True)
        assert dry.status == "dry_run" and dry.report is None
        assert not settings.reports_directory.exists()
        a = svc.generate(s, settings, now=NOW)
        b = svc.generate(s, settings, now=NOW)  # same second -> suffixed file
    assert a.file_path != b.file_path and a.file_path.is_file() and b.file_path.is_file()
    assert b.file_path.stem.endswith("_2")


def test_send_records_delivery_and_blocks_duplicates(env):
    db, settings, _ = env
    mailer = FakeMailer()
    with db.session() as s:
        gen = svc.generate(s, settings)
        res = svc.send_report(s, settings, gen.report, mailer=mailer)
        assert res.status == "sent"
        again = svc.send_report(s, settings, gen.report, mailer=mailer)
        assert again.status == "skipped" and "already sent" in again.message
        forced = svc.send_report(s, settings, gen.report, force=True, mailer=mailer)
        assert forced.status == "sent" and forced.delivery.forced
    assert len(mailer.sent) == 2
    msg = mailer.sent[0]
    assert "1 high match" in msg["Subject"] and msg["To"] == "me@example.com"
    (att,) = list(msg.iter_attachments())
    assert att.get_filename() == gen.file_path.name
    body = msg.get_body(("plain",)).get_content()
    assert "82.5  Java Developer - Acme (Pune, India)" in body and "1 verified source(s) failed" in body
    with db.session() as s:
        deliveries = s.scalars(select(ReportDelivery).order_by(ReportDelivery.attempted_at)).all()
        assert [d.status for d in deliveries] == [DeliveryStatus.SENT, DeliveryStatus.SENT]
        assert deliveries[0].attachment_included and deliveries[0].recipients == ["me@example.com"]


def test_smtp_failure_keeps_workbook_and_records_failure(env):
    db, settings, _ = env
    with db.session() as s:
        gen = svc.generate(s, settings)
        res = svc.send_report(s, settings, gen.report,
                              mailer=FakeMailer(EmailSendError("SMTP error (TimeoutError): timed out")))
        assert res.status == "failed" and "workbook is kept" in res.message
    assert gen.file_path.is_file()
    with db.session() as s:
        d = s.scalars(select(ReportDelivery)).one()
        assert d.status == DeliveryStatus.FAILED and "timed out" in d.error_message
        log = s.scalars(select(SystemExecutionLog).where(SystemExecutionLog.operation == "send_report")).one()
        assert log.status.value == "failed"
        # a failed send does not count as sent: the next attempt is allowed
        assert svc.send_report(s, settings, s.get(Report, gen.report.id), mailer=FakeMailer()).status == "sent"


def test_missing_credentials_are_recorded_without_secrets(env):
    db, settings, _ = env
    unconfigured = settings.model_copy(update={"email_credentials": EmailCredentials()})
    with db.session() as s:
        gen = svc.generate(s, unconfigured)
        res = svc.send_report(s, unconfigured, gen.report, mailer=FakeMailer())
        assert res.status == "failed" and "SMTP_APP_PASSWORD is not set" in res.message
        test = svc.send_test_email(s, unconfigured)
        assert test.status == "failed"
    with db.session() as s:
        assert s.scalar(select(func.count()).select_from(ReportDelivery)
                        .where(ReportDelivery.status == DeliveryStatus.FAILED)) == 2


def test_generation_failure_is_recorded(env, monkeypatch):
    db, settings, _ = env

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(svc, "write_workbook", broken)
    with db.session() as s:
        gen = svc.generate(s, settings)
    assert gen.status == "failed" and "disk full" in gen.error
    with db.session() as s:
        r = s.scalars(select(Report)).one()
        assert r.status == ReportStatus.FAILED and r.file_path is None and "disk full" in r.error_message
        with pytest.raises(svc.ReportError):
            svc.send_report(s, settings, r, mailer=FakeMailer())


def test_daily_digest_is_sent_once_per_day(env):
    db, settings, _ = env
    mailer = FakeMailer()
    with db.session() as s:
        gen, sent = svc.run_digest(s, settings, mailer=mailer, now=NOW)
        assert gen.status == "generated" and sent.status == "sent"
    with db.session() as s:
        gen2, sent2 = svc.run_digest(s, settings, mailer=mailer, now=NOW + timedelta(minutes=5))
        assert gen2 is None and sent2.status == "skipped"
        gen3, sent3 = svc.run_digest(s, settings, mailer=mailer, force=True, now=NOW + timedelta(minutes=6))
        assert sent3.status == "sent"
        _, would_skip = svc.run_digest(s, settings, dry_run=True, now=NOW)
        assert would_skip.status == "skipped"  # a dry run reports what a real run would do
        _, preview = svc.run_digest(s, settings, dry_run=True, force=True, now=NOW)
        assert preview.status == "preview" and "Profile: Test Candidate" in preview.text
    assert len(mailer.sent) == 2
    with db.session() as s:
        assert s.scalar(select(func.count()).select_from(Report)) == 2  # the skipped run wrote nothing


@pytest.fixture
def client(env):
    from job_engine.main import create_app

    db, settings, ids = env
    app = create_app(settings=settings, database=db)
    app.state.report_mailer = FakeMailer()
    with TestClient(app) as c:
        yield c, app.state.report_mailer, settings


def test_reports_api(client):
    c, mailer, settings = client
    status = c.get("/api/reports/email-status").json()
    assert status["configured"] is True and status["recipients"] == ["me***@example.com"]
    assert APP_PASSWORD not in str(status) and status["password_set"] is True

    dry = c.post("/api/reports", json={"dry_run": True}).json()
    assert dry["status"] == "dry_run" and dry["email"]["status"] == "preview" and "text" in dry["email"]
    assert c.get("/api/reports").json()["total"] == 0

    made = c.post("/api/reports", json={}).json()
    rid = made["report"]["id"]
    assert made["status"] == "generated" and made["sheet_rows"]["Top Matches"] == 1 and "email" not in made
    assert "file_path" not in made["report"]  # only the file name is exposed

    dl = c.get(f"/api/reports/{rid}/download")
    assert dl.status_code == 200 and dl.content[:2] == b"PK"
    assert "attachment" in dl.headers["content-disposition"]

    assert c.post(f"/api/reports/{rid}/send", json={"dry_run": True}).json()["status"] == "preview"
    assert mailer.sent == []
    sent = c.post(f"/api/reports/{rid}/send", json={}).json()
    assert sent["status"] == "sent" and sent["delivery"]["recipients"] == ["me***@example.com"]
    assert c.post(f"/api/reports/{rid}/send", json={}).json()["status"] == "skipped"
    detail = c.get(f"/api/reports/{rid}").json()
    assert [d["status"] for d in detail["deliveries"]] == ["sent"]

    digest = c.post("/api/reports", json={"send": True}).json()
    assert digest["email"]["status"] == "skipped"  # today's digest already went out via the same report day

    assert c.post("/api/reports/test-email", json={}).json()["status"] == "sent"
    assert len(mailer.sent) == 2
    assert c.get(f"/api/reports/{uuid.uuid4()}").status_code == 404
    assert c.get(f"/api/reports/{uuid.uuid4()}/download").status_code == 404
    public = c.get("/api/settings/public").json()
    assert public["email"]["smtp_host"] == "smtp.gmail.com" and APP_PASSWORD not in str(public)
    assert "me@example.com" not in str(public)
