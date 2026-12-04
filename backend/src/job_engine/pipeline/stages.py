"""The daily pipeline stages (M12), in dependency order.

Each stage wraps an existing service, so a pipeline run does exactly what the
individual commands do. A stage returns a ``StageOutcome``; it raises only for
unexpected errors (the runner records them, retries transient ones, and moves on).

| # | stage      | work                                                                 |
|---|------------|----------------------------------------------------------------------|
| 1 | discovery  | public company directories + careers/ATS detection (pending_review)  |
| 1 | search     | search-engine discovery (off by default)                              |
| 2+4 | ats      | refresh verified ATS boards and collect jobs (ingest + lifecycle + dedupe per source) |
| 3 | crawl      | verified custom career pages (same ingest pipeline)                   |
| 5 | normalize  | bounded re-normalization and dedupe sweep over all jobs               |
| 6 | lifecycle  | expirations/reopenings recorded during this run + source health       |
| 7 | screening  | deterministic candidate filtering                                     |
| 8 | matching   | Claude Code CLI on pending tasks only (cached results reused)         |
| 9 | report     | Excel workbook                                                        |
| 10 | email     | Gmail digest (once per day unless forced)                             |
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from job_engine.models import Job, JobDiscoveryRun, JobMatchTask, JobSourceHistory, Report
from job_engine.models.enums import DiscoveryRunType, MatchTaskStatus, ReportStatus, StageStatus
from job_engine.services import reports as report_svc
from job_engine.services.candidate_profiles import ProfileNotFoundError, default_profile
from job_engine.services.company_discovery import DetectionTarget
from job_engine.services.dashboard import source_health

if TYPE_CHECKING:
    from job_engine.pipeline.runner import PipelineContext


class TransientStageError(Exception):
    """Raised by a stage when retrying the whole stage later may succeed."""


@dataclass
class StageOutcome:
    status: StageStatus
    message: str | None = None
    counts: dict[str, Any] = field(default_factory=dict)


def _ok(counts: dict[str, Any] | None = None, message: str | None = None) -> StageOutcome:
    return StageOutcome(StageStatus.SUCCEEDED, message, counts or {})


def _skip(message: str, counts: dict[str, Any] | None = None) -> StageOutcome:
    return StageOutcome(StageStatus.SKIPPED, message, counts or {})


def _from_run_status(status: str) -> StageStatus:
    return {"succeeded": StageStatus.SUCCEEDED, "partially_succeeded": StageStatus.PARTIAL,
            "failed": StageStatus.FAILED}.get(status, StageStatus.PARTIAL)


# ------------------------------------------------------------------ 1. discovery
def discovery(ctx: PipelineContext) -> StageOutcome:
    cfg = ctx.settings.pipeline
    service = ctx.services.discovery()
    counts: dict[str, Any] = {}
    errors: list[str] = []
    for key in cfg.directory_sources:
        try:
            rep = service.run_directory(key, limit=cfg.directory_limit)
            counts[f"directory:{key}"] = rep.counts()
            if rep.status not in ("succeeded",):
                errors.append(f"{key}: {rep.error or rep.status}")
        except Exception as exc:  # one directory failing must not stop detection
            errors.append(f"{key}: {type(exc).__name__}: {exc}")
    if cfg.detection_limit:
        targets = _detection_targets(ctx, service, cfg.detection_limit, cfg.detection_recheck_days)
        if targets:
            run_id = service.start_detection_run(targets)
            rep = service.execute_detection(targets, run_id=run_id, dry_run=False)
            counts["detection"] = {"companies": len(targets), **rep.counts()}
            if rep.status not in ("succeeded",):
                errors.append(f"detection: {rep.error or rep.status}")
        else:
            counts["detection"] = {"companies": 0}
    message = "New companies and sources stay pending_review until you verify them."
    if errors:
        return StageOutcome(StageStatus.PARTIAL, "; ".join(errors)[:1000], counts)
    return _ok(counts, message)


def _detection_targets(ctx: PipelineContext, service: Any, limit: int, recheck_days: int) -> list[DetectionTarget]:
    """Companies without a career source that were not probed in the last ``recheck_days``."""
    since = ctx.now - timedelta(days=recheck_days)
    with ctx.db.session() as s:
        recent: set[str] = set()
        for meta in s.scalars(select(JobDiscoveryRun.run_metadata).where(
                JobDiscoveryRun.run_type == DiscoveryRunType.CAREER_DETECTION, JobDiscoveryRun.started_at >= since)):
            recent.update((meta or {}).get("company_ids", []))
        candidates = service.detection_candidates(s, company_ids=None, limit=limit + len(recent),
                                                  include_with_sources=False)
        return [DetectionTarget(c.id, c.name, c.website_domain, c.careers_url)
                for c in candidates if str(c.id) not in recent][:limit]


def search(ctx: PipelineContext) -> StageOutcome:
    service = ctx.services.search()
    if service.default_provider() is None:
        return _skip("No search provider is enabled (search.enabled_providers)")
    rep = service.run()
    counts = rep.counts()
    if rep.status == "blocked" or rep.stopped_reason:
        return StageOutcome(StageStatus.PARTIAL, f"Search stopped: {rep.stopped_reason or rep.status}"
                            + (f" (blocked until {rep.blocked_until})" if rep.blocked_until else ""), counts)
    return StageOutcome(_from_run_status(rep.status), None, counts)


# ------------------------------------------------------------------ 2+4. ATS boards
def ats(ctx: PipelineContext) -> StageOutcome:
    service = ctx.services.collection()
    providers = ctx.options.providers or ctx.settings.pipeline.ats_providers or [None]
    with ctx.db.session() as s:
        selected = sum(len(service.select_sources(s, ctx.options.source_ids or None, p)) for p in providers)
    if selected == 0:
        return _skip("No verified ATS board sources to collect. Verify companies/sources first "
                     "(dashboard Companies page or scripts/discover_companies.py).")
    totals: Counter[str] = Counter()
    statuses: list[str] = []
    failures: list[str] = []
    for provider in providers:
        rep = service.run(source_ids=ctx.options.source_ids or None, provider=provider,
                          run_type=DiscoveryRunType.SCHEDULED if ctx.trigger == "scheduled" else DiscoveryRunType.MANUAL)
        totals.update(rep.totals())
        statuses.append(rep.status)
        failures += [f"{s.company}: {s.error}" for s in rep.sources if s.status == "failed"][:5]
    counts = dict(totals)
    status = _combine_statuses(statuses)
    msg = f"{counts.get('sources_failed', 0)} source(s) failed: " + "; ".join(failures)[:800] if failures else None
    return StageOutcome(status, msg, counts)


def crawl(ctx: PipelineContext) -> StageOutcome:
    service = ctx.services.crawler()
    with ctx.db.session() as s:
        selected = len(service.select_sources(s, ctx.options.source_ids or None))
    if selected == 0:
        return _skip("No verified career-page sources to crawl")
    rep = service.run(source_ids=ctx.options.source_ids or None)
    totals = rep.totals()
    bad = [f"{s.company}: {s.status}" + (f" ({s.reason})" if s.reason else "")
           for s in rep.sources if s.status not in ("succeeded", "empty")][:5]
    return StageOutcome(_from_run_status(rep.status), "; ".join(bad)[:800] or None, totals)


def _combine_statuses(statuses: list[str]) -> StageStatus:
    mapped = [_from_run_status(s) for s in statuses]
    if all(m == StageStatus.SUCCEEDED for m in mapped):
        return StageStatus.SUCCEEDED
    if all(m == StageStatus.FAILED for m in mapped):
        return StageStatus.FAILED
    return StageStatus.PARTIAL


# ------------------------------------------------------------------ 5. normalize + dedupe
def normalize(ctx: PipelineContext) -> StageOutcome:
    service = ctx.services.maintenance()
    n = ctx.settings.pipeline.normalize_max_batches
    norm = service.normalize(mode="apply", max_batches=n)
    dedupe = service.dedupe(mode="apply", max_batches=n)
    counts = {"normalize_examined": norm.examined, "normalize_changed": norm.changed,
              "dedupe_examined": dedupe.examined, "dedupe_changed": dedupe.changed, **{
                  f"dedupe_{k}": v for k, v in (dedupe.dedupe or {}).items() if isinstance(v, int)}}
    unfinished = [r.operation for r in (norm, dedupe) if not r.finished]
    if unfinished:
        return StageOutcome(StageStatus.PARTIAL, f"Stopped at the batch limit ({n}) for: {', '.join(unfinished)}; "
                            "the next run continues", counts)
    return _ok(counts)


# ------------------------------------------------------------------ 6. lifecycle
def lifecycle(ctx: PipelineContext) -> StageOutcome:
    """Expiry/reopening is applied per source during collection (M8 rules); this
    stage records what changed during this run and the health of the sources."""
    with ctx.db.session() as s:
        changes = dict(s.execute(select(JobSourceHistory.change_type, func.count())
                                 .where(JobSourceHistory.created_at >= ctx.started_at)
                                 .group_by(JobSourceHistory.change_type)).all())
        active = s.scalar(select(func.count()).select_from(Job).where(Job.status == "active")) or 0
        health = source_health(s, ctx.now)
    counts = {"changes": {k.value if hasattr(k, "value") else k: v for k, v in changes.items()},
              "active_jobs": active, "sources": health}
    if health["failing"]:
        return StageOutcome(StageStatus.SUCCEEDED, f"{health['failing']} verified source(s) failed on their last fetch "
                            "(see dashboard ATS Providers / Companies)", counts)
    return _ok(counts)


# ------------------------------------------------------------------ 7-8. matching
def _profile_id(ctx: PipelineContext) -> uuid.UUID | None:
    with ctx.db.session() as s:
        try:
            return default_profile(s).id
        except ProfileNotFoundError:
            return None


def screening(ctx: PipelineContext) -> StageOutcome:
    pid = _profile_id(ctx)
    if pid is None:
        return _skip("No single active candidate profile: create one in the dashboard Settings page or "
                     "scripts/manage_profile.py import FILE")
    rep = ctx.services.matching().screen(pid)
    counts = {k: v for k, v in rep.as_dict().items() if isinstance(v, int)}
    return _ok(counts, "; ".join(rep.profile_warnings)[:500] or None)


def matching(ctx: PipelineContext) -> StageOutcome:
    pid = _profile_id(ctx)
    if pid is None:
        return _skip("No single active candidate profile")
    service = ctx.services.matching()
    with ctx.db.session() as s:
        pending = s.scalar(select(func.count()).select_from(JobMatchTask).where(
            JobMatchTask.candidate_profile_id == pid, JobMatchTask.status == MatchTaskStatus.PENDING)) or 0
    if pending == 0:
        return _ok({"pending": 0}, "Nothing pending (cached evaluations are reused)")
    if not ctx.settings.claude.enabled:
        return _skip(f"claude.enabled is false; {pending} task(s) stay pending", {"pending": pending})
    if not service.cli.available():
        return StageOutcome(StageStatus.PARTIAL, f"Claude Code CLI not available; {pending} task(s) stay pending "
                            "for the next run", {"pending": pending})
    rep = service.evaluate(pid, max_batches=ctx.options.max_matching_batches
                           or ctx.settings.pipeline.matching_max_batches)
    counts = {k: v for k, v in rep.as_dict().items() if isinstance(v, int)}
    if rep.status in ("completed", "nothing_pending"):
        status = StageStatus.SUCCEEDED if rep.remaining_pending == 0 else StageStatus.PARTIAL
        msg = f"{rep.remaining_pending} task(s) left for the next run (batch limit)" if rep.remaining_pending else None
        return StageOutcome(status, msg, counts)
    return StageOutcome(StageStatus.PARTIAL, f"Evaluation {rep.status}: {rep.message or ''}".strip(), counts)


# ------------------------------------------------------------------ 9-10. report + email
def report(ctx: PipelineContext) -> StageOutcome:
    with ctx.db.session() as s:
        gen = report_svc.generate(s, ctx.settings)
        if gen.status != "generated":
            ctx.report_id = None
            return StageOutcome(StageStatus.FAILED, gen.error, gen.sheet_rows)
        ctx.report_id = gen.report.id
        file_name = gen.file_path.name if gen.file_path else None
    return _ok({**gen.sheet_rows, "report_id": str(ctx.report_id)}, f"Workbook: reports/{file_name}")


def email(ctx: PipelineContext) -> StageOutcome:
    if not ctx.settings.email.enabled:
        return _skip("email.enabled is false")
    with ctx.db.session() as s:
        if not ctx.options.force_email and (done := report_svc.todays_sent_report(s, ctx.settings, ctx.now)):
            return _skip(f"Today's digest was already sent (report {done.id}); use --force-email to resend")
        report_obj = s.get(Report, ctx.report_id) if ctx.report_id else report_svc.latest_report(s)
        if report_obj is None or report_obj.status != ReportStatus.GENERATED:
            return _skip("No generated report to send (the report stage did not produce one)")
        res = report_svc.send_report(s, ctx.settings, report_obj, force=ctx.options.force_email,
                                     mailer=ctx.services.mailer())
    if res.status == "sent":
        return _ok({"recipients": len(ctx.settings.email_credentials.recipients)}, res.message)
    if res.status == "skipped":
        return _skip(res.message)
    if res.transient:
        raise TransientStageError(res.message)
    return StageOutcome(StageStatus.FAILED, res.message + (" Fix: python scripts/reports.py email-status"
                                                           if res.problems else ""))


StageFn = Callable[["PipelineContext"], StageOutcome]
STAGE_FUNCTIONS: dict[str, StageFn] = {
    "discovery": discovery, "search": search, "ats": ats, "crawl": crawl, "normalize": normalize,
    "lifecycle": lifecycle, "screening": screening, "matching": matching, "report": report, "email": email,
}
STAGE_TITLES = {
    "discovery": "Discover companies and career sources",
    "search": "Search-engine discovery",
    "ats": "Refresh ATS boards and collect jobs",
    "crawl": "Crawl custom career pages",
    "normalize": "Normalize and deduplicate jobs",
    "lifecycle": "Job lifecycle and history",
    "screening": "Deterministic candidate filtering",
    "matching": "Claude matching (pending tasks)",
    "report": "Generate Excel report",
    "email": "Send Gmail digest",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
