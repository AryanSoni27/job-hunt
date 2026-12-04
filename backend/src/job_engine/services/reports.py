"""Report generation and email delivery with an audit trail (M11).

- Every generation is recorded in ``reports`` (failed ones too, with the error).
- Every send attempt is recorded in ``report_deliveries``; a report that was
  already sent is not sent again unless ``force=True``.
- If sending fails, the workbook stays on disk and the failure is recorded.
- ``dry_run`` never writes a file, a row or an email.
- A PostgreSQL advisory lock serializes generate/send so two concurrent runs
  cannot both send the same digest.

Callers own the transaction (commit after each call).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from job_engine.config.settings import Settings
from job_engine.models import Report, ReportDelivery
from job_engine.models.enums import DeliveryStatus, ExecutionStatus, ReportStatus
from job_engine.reporting import data as report_data
from job_engine.reporting.email import (
    EmailConfigError,
    EmailSendError,
    SmtpMailer,
    build_message,
    mask_address,
    plan_attachment,
    render_digest,
    validate_config,
)
from job_engine.reporting.excel import write_workbook
from job_engine.services.execution_log import record_execution

logger = logging.getLogger(__name__)

COMPONENT = "reports"
DAILY = "daily"
_LOCK_KEY = 0x4A_4F_42_52_45_50  # "JOBREP": serializes report generation / sending


class ReportError(Exception):
    """Invalid request (unknown report, report without a file, ...)."""


@dataclass
class GenerateResult:
    status: Literal["generated", "failed", "dry_run"]
    report: Report | None
    sheet_rows: dict[str, int]
    summary: dict[str, Any]
    file_path: Path | None = None
    error: str | None = None
    profile_name: str | None = None


@dataclass
class SendResult:
    status: Literal["sent", "failed", "skipped", "preview"]
    message: str
    delivery: ReportDelivery | None = None
    subject: str | None = None
    text: str | None = None
    html: str | None = None
    problems: list[str] = field(default_factory=list)
    transient: bool = False  # a failed send that may succeed when retried


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _lock(session: Session) -> None:
    session.execute(select(func.pg_advisory_xact_lock(_LOCK_KEY)))


def _tz(settings: Settings) -> ZoneInfo:
    return ZoneInfo(settings.reports.timezone)


def report_path(settings: Settings, report: Report) -> Path | None:
    """Absolute path of a report file, only if it is inside the reports directory."""
    if not report.file_path:
        return None
    base = settings.reports_directory.resolve()
    path = (settings.project_root / report.file_path).resolve()
    return path if path.is_relative_to(base) else None


def _relative(settings: Settings, path: Path) -> str:
    try:
        return path.resolve().relative_to(settings.project_root.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _new_file(settings: Settings, local_now: datetime) -> Path:
    directory = settings.reports_directory
    stem = f"job_report_{local_now:%Y%m%d_%H%M%S}"
    path, n = directory / f"{stem}.xlsx", 2
    while path.exists():  # never overwrite an earlier report
        path, n = directory / f"{stem}_{n}.xlsx", n + 1
    return path


# ------------------------------------------------------------------ generate
def generate(session: Session, settings: Settings, *, profile_id: uuid.UUID | None = None,
             now: datetime | None = None, dry_run: bool = False) -> GenerateResult:
    started = _now()  # audit timestamps always use the real clock
    now = now or started  # logical time: report date, file name, "new jobs" window
    tz = _tz(settings)
    local_now = now.astimezone(tz)
    collected = report_data.collect(session, settings, now, profile_id)
    rows = {s.name: len(s.rows) for s in collected.sheets}
    if dry_run:
        return GenerateResult("dry_run", None, rows, collected.summary, profile_name=collected.profile_name)

    _lock(session)
    path = _new_file(settings, local_now)
    meta = [("Report", "Global Job Discovery Engine - daily report"),
            ("Generated", local_now.replace(tzinfo=None)),
            ("Time zone", settings.reports.timezone),
            ("Candidate profile", collected.profile_name or "none (no active profile)"),
            ("High match = score >=", collected.summary["high_match_threshold"]),
            ("New jobs window (hours)", settings.reports.new_jobs_hours),
            ("Closed jobs window (days)", settings.reports.closed_jobs_days)]
    report = Report(report_type=DAILY, report_date=local_now.date(), candidate_profile_id=collected.profile_id,
                    generated_at=started, sheet_rows=rows, summary=_json_safe(collected.summary))
    try:
        write_workbook(path, collected.sheets, meta, tz)
    except Exception as exc:  # recorded, never swallowed silently
        logger.exception("Report generation failed")
        report.status = ReportStatus.FAILED
        report.error_message = f"{type(exc).__name__}: {exc}"
        session.add(report)
        session.flush()
        record_execution(session, component=COMPONENT, operation="generate", status=ExecutionStatus.FAILED,
                         started_at=started, error_message=report.error_message,
                         metadata={"report_id": str(report.id)})
        return GenerateResult("failed", report, rows, collected.summary, error=report.error_message)

    report.status = ReportStatus.GENERATED
    report.file_path = _relative(settings, path)
    report.file_size_bytes = path.stat().st_size
    session.add(report)
    session.flush()
    record_execution(session, component=COMPONENT, operation="generate", status=ExecutionStatus.SUCCEEDED,
                     started_at=started, records_processed=sum(rows.values()),
                     metadata={"report_id": str(report.id), "file": report.file_path, "sheets": rows})
    logger.info("Report %s written to %s", report.id, report.file_path)
    return GenerateResult("generated", report, rows, collected.summary, file_path=path)


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_json_safe(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "value") and not isinstance(value, int | float | str | bool):
        return value.value  # enums
    return value


# ------------------------------------------------------------------ send
def _sent_delivery(session: Session, report_id: uuid.UUID) -> ReportDelivery | None:
    return session.scalars(select(ReportDelivery).where(
        ReportDelivery.report_id == report_id, ReportDelivery.status == DeliveryStatus.SENT)
        .order_by(ReportDelivery.attempted_at.desc()).limit(1)).first()


def compose(settings: Settings, report: Report, *, dry_run_note: str | None = None) -> tuple[str, str, str, Any]:
    tz = _tz(settings)
    path = report_path(settings, report)
    attachment = plan_attachment(path, settings.email.max_attachment_mb) if path else None
    profile = report.candidate_profile.full_name if report.candidate_profile else None
    subject, text, html = render_digest(
        report.summary or {}, generated_at=report.generated_at.astimezone(tz), report_date=str(report.report_date),
        tz_name=settings.reports.timezone, profile_name=profile, attachment=attachment,
        subject_prefix=settings.email.subject_prefix)
    if dry_run_note:
        text += f"\n{dry_run_note}\n"
    return subject, text, html, attachment


def send_report(session: Session, settings: Settings, report: Report, *, force: bool = False,
                dry_run: bool = False, mailer: SmtpMailer | None = None, now: datetime | None = None) -> SendResult:
    if report.status != ReportStatus.GENERATED:
        raise ReportError("Only successfully generated reports can be sent")
    if not dry_run:
        _lock(session)
    previous = _sent_delivery(session, report.id)
    if previous and not force:
        return SendResult("skipped", f"Report already sent at {previous.completed_at or previous.attempted_at:%Y-%m-%d %H:%M} UTC;"
                          " use force to send again", previous)

    subject, text, html, attachment = compose(settings, report)
    creds = settings.email_credentials
    problems = validate_config(settings.email, creds)
    if dry_run:
        return SendResult("preview", "Preview only: nothing was sent", None, subject, text, html, problems)

    started = _now()
    delivery = ReportDelivery(report_id=report.id, kind="report", recipients=list(creds.recipients),
                              subject=subject[:300], forced=bool(force and previous), attempted_at=started,
                              attachment_included=bool(attachment and attachment.included),
                              attachment_size_bytes=attachment.size_bytes if attachment else None)
    return _deliver(session, settings, delivery, subject, text, html, attachment, problems, mailer, started)


def _deliver(session: Session, settings: Settings, delivery: ReportDelivery, subject: str, text: str,
             html: str | None, attachment: Any, problems: list[str], mailer: SmtpMailer | None,
             started: datetime) -> SendResult:
    creds = settings.email_credentials
    operation = "send_test_email" if delivery.kind == "test" else "send_report"
    try:
        if problems:
            raise EmailConfigError(problems)
        msg = build_message(sender=creds.sender or creds.username, recipients=creds.recipients, subject=subject,
                            text=text, html_body=html, attachment=attachment)
        (mailer or SmtpMailer(settings.email, creds)).send(msg)
    except (EmailConfigError, EmailSendError, OSError) as exc:
        reason = ("Email is not configured: " + "; ".join(exc.problems)) if isinstance(exc, EmailConfigError) \
            else str(exc)
        delivery.status = DeliveryStatus.FAILED
        delivery.error_message = reason
        delivery.completed_at = _now()
        session.add(delivery)
        session.flush()
        record_execution(session, component=COMPONENT, operation=operation, status=ExecutionStatus.FAILED,
                         started_at=started, error_message=delivery.error_message,
                         metadata={"delivery_id": str(delivery.id),
                                   "report_id": str(delivery.report_id) if delivery.report_id else None})
        logger.warning("Email delivery failed: %s", delivery.error_message)
        where = " The workbook is kept on disk." if delivery.report_id else ""
        return SendResult("failed", f"{delivery.error_message}.{where}", delivery, subject, problems=problems,
                          transient=bool(getattr(exc, "transient", False)))

    delivery.status = DeliveryStatus.SENT
    delivery.completed_at = _now()
    session.add(delivery)
    session.flush()
    record_execution(session, component=COMPONENT, operation=operation, status=ExecutionStatus.SUCCEEDED,
                     started_at=started, records_processed=len(creds.recipients),
                     metadata={"delivery_id": str(delivery.id),
                               "report_id": str(delivery.report_id) if delivery.report_id else None})
    logger.info("Email sent to %d recipient(s)", len(creds.recipients))
    return SendResult("sent", f"Sent to {len(creds.recipients)} recipient(s)", delivery, subject)


def send_test_email(session: Session, settings: Settings, *, dry_run: bool = False,
                    mailer: SmtpMailer | None = None, now: datetime | None = None) -> SendResult:
    now = now or _now()
    creds = settings.email_credentials
    problems = validate_config(settings.email, creds)
    local = now.astimezone(_tz(settings))
    subject = f"{settings.email.subject_prefix} Test email".strip()
    text = (f"This is a test email from the Global Job Discovery Engine, sent {local:%Y-%m-%d %H:%M} "
            f"({settings.reports.timezone}).\n\nIf you received it, Gmail SMTP delivery is configured correctly.\n")
    if dry_run:
        return SendResult("preview", "Preview only: nothing was sent", None, subject, text, None, problems)
    delivery = ReportDelivery(report_id=None, kind="test", recipients=list(creds.recipients), subject=subject,
                              attempted_at=_now())
    return _deliver(session, settings, delivery, subject, text, None, None, problems, mailer, delivery.attempted_at)


# ------------------------------------------------------------------ daily digest
def todays_sent_report(session: Session, settings: Settings, now: datetime) -> Report | None:
    today = now.astimezone(_tz(settings)).date()
    return session.scalars(
        select(Report).join(ReportDelivery, ReportDelivery.report_id == Report.id)
        .where(Report.report_type == DAILY, Report.report_date == today, ReportDelivery.status == DeliveryStatus.SENT)
        .order_by(Report.generated_at.desc()).limit(1)).first()


def run_digest(session: Session, settings: Settings, *, force: bool = False, dry_run: bool = False,
               send: bool = True, mailer: SmtpMailer | None = None,
               now: datetime | None = None) -> tuple[GenerateResult | None, SendResult | None]:
    """Generate today's report and email it, unless today's digest was already sent."""
    now = now or _now()
    if not dry_run:
        _lock(session)
    if send and not force and (done := todays_sent_report(session, settings, now)):
        return None, SendResult("skipped", f"Today's digest was already sent (report {done.id}); use force to "
                                "send another")
    gen = generate(session, settings, now=now, dry_run=dry_run)
    if dry_run:
        tz = _tz(settings)
        subject, text, html = render_digest(
            gen.summary, generated_at=now.astimezone(tz), report_date=str(now.astimezone(tz).date()),
            tz_name=settings.reports.timezone, profile_name=gen.profile_name, attachment=None,
            subject_prefix=settings.email.subject_prefix)
        problems = validate_config(settings.email, settings.email_credentials)
        return gen, SendResult("preview", "Dry run: no workbook written, nothing sent", None, subject,
                               text, html, problems)
    if gen.status != "generated" or not send:
        return gen, None
    return gen, send_report(session, settings, gen.report, force=force, mailer=mailer, now=now)


# ------------------------------------------------------------------ queries / serialization
def get_report(session: Session, report_id: uuid.UUID) -> Report | None:
    return session.scalars(select(Report).where(Report.id == report_id)
                           .options(selectinload(Report.deliveries), selectinload(Report.candidate_profile))).first()


def latest_report(session: Session) -> Report | None:
    return session.scalars(select(Report).where(Report.status == ReportStatus.GENERATED)
                           .options(selectinload(Report.deliveries), selectinload(Report.candidate_profile))
                           .order_by(Report.generated_at.desc()).limit(1)).first()


def list_reports(session: Session, limit: int = 20, offset: int = 0) -> dict[str, Any]:
    total = session.scalar(select(func.count()).select_from(Report)) or 0
    items = session.scalars(select(Report).options(selectinload(Report.deliveries))
                            .order_by(Report.generated_at.desc()).limit(limit).offset(offset)).all()
    return {"total": total, "limit": limit, "offset": offset, "items": [report_dict(r) for r in items]}


def delivery_dict(d: ReportDelivery) -> dict[str, Any]:
    return {"id": str(d.id), "report_id": str(d.report_id) if d.report_id else None, "kind": d.kind,
            "status": d.status.value, "recipients": [mask_address(r) for r in d.recipients or []],
            "subject": d.subject, "forced": d.forced, "attachment_included": d.attachment_included,
            "attachment_size_bytes": d.attachment_size_bytes, "error_message": d.error_message,
            "attempted_at": d.attempted_at, "completed_at": d.completed_at}


def report_dict(r: Report) -> dict[str, Any]:
    return {"id": str(r.id), "report_type": r.report_type, "report_date": r.report_date, "status": r.status.value,
            "file_name": Path(r.file_path).name if r.file_path else None, "file_size_bytes": r.file_size_bytes,
            "sheet_rows": r.sheet_rows, "summary": {k: v for k, v in (r.summary or {}).items() if k != "top_matches"},
            "error_message": r.error_message, "generated_at": r.generated_at,
            "deliveries": [delivery_dict(d) for d in r.deliveries]}


def email_status(settings: Settings) -> dict[str, Any]:
    """Configuration state without secrets (addresses masked, no password)."""
    cfg, creds = settings.email, settings.email_credentials
    problems = validate_config(cfg, creds)
    return {"enabled": cfg.enabled, "configured": not problems, "problems": problems,
            "smtp_host": cfg.smtp_host, "smtp_port": cfg.smtp_port, "security": cfg.security,
            "sender": mask_address(creds.sender) if creds.sender else None,
            "recipients": [mask_address(r) for r in creds.recipients],
            "password_set": bool(creds.password.get_secret_value()),
            "max_attachment_mb": cfg.max_attachment_mb}
