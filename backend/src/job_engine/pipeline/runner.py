"""Daily pipeline orchestration (M12).

- One run at a time: a PostgreSQL session-level advisory lock held on a dedicated
  connection for the whole run (released automatically if the process dies).
- Every run and stage is recorded (``pipeline_runs`` / ``pipeline_stage_runs``)
  as it happens, so partial completion is visible while it runs and afterwards.
- Stages are isolated: an exception in one stage is recorded and the next stage
  still runs. Only transient errors (network, DB connection, SMTP timeouts) are
  retried, with a bounded number of attempts.
- Reruns are idempotent because every stage is: ingest upserts, screening skips
  unchanged jobs, Claude results are cached, the digest is sent once per day.
- ``plan()`` (dry run) touches no network and writes nothing.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import requests
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, DisconnectionError, OperationalError

from job_engine.config.settings import PIPELINE_STAGES, Settings
from job_engine.database.connection import Database
from job_engine.http_client import HttpClient, HttpError
from job_engine.models import JobMatchTask, PipelineRun, PipelineStageRun
from job_engine.models.enums import ExecutionStatus, MatchTaskStatus, RunStatus, StageStatus
from job_engine.pipeline import stages as st
from job_engine.reporting.email import validate_config
from job_engine.services.execution_log import record_execution

logger = logging.getLogger(__name__)

LOCK_KEY = 0x4A_4F_42_50_49_50  # "JOBPIP"
COMPONENT = "pipeline"


class PipelineBusyError(RuntimeError):
    """Another pipeline run holds the lock."""


def is_transient(exc: BaseException) -> bool:
    """Errors where trying the stage again later may help."""
    if isinstance(exc, st.TransientStageError):
        return True
    if isinstance(exc, HttpError):
        return bool(getattr(exc, "retryable", False))
    if isinstance(exc, OperationalError | DisconnectionError):
        return True
    if isinstance(exc, DBAPIError):
        return bool(exc.connection_invalidated)
    return isinstance(exc, TimeoutError | ConnectionError | requests.ConnectionError | requests.Timeout)


@dataclass
class PipelineOptions:
    stages: list[str] | None = None  # None = all enabled stages
    skip: list[str] = field(default_factory=list)
    providers: list[str] = field(default_factory=list)
    source_ids: list[uuid.UUID] = field(default_factory=list)
    max_matching_batches: int | None = None
    force_email: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"stages": self.stages, "skip": self.skip, "providers": self.providers,
                "source_ids": [str(s) for s in self.source_ids], "max_matching_batches": self.max_matching_batches,
                "force_email": self.force_email}


class PipelineServices:
    """Builds the services lazily; tests override individual factories."""

    def __init__(self, db: Database, settings: Settings, **overrides: Callable[[], Any]) -> None:
        self.db, self.settings = db, settings
        self._overrides = overrides
        self._cache: dict[str, Any] = {}
        self._http: HttpClient | None = None

    def _get(self, name: str, build: Callable[[], Any]) -> Any:
        if name not in self._cache:
            self._cache[name] = self._overrides[name]() if name in self._overrides else build()
        return self._cache[name]

    def http(self) -> HttpClient:
        if self._http is None:
            self._http = HttpClient(self.settings.http)
        return self._http

    def discovery(self):
        from job_engine.services.company_discovery import CompanyDiscoveryService
        return self._get("discovery", lambda: CompanyDiscoveryService(self.db, self.http(), self.settings))

    def search(self):
        from job_engine.services.search_discovery import SearchDiscoveryService
        return self._get("search", lambda: SearchDiscoveryService(self.db, self.settings))

    def collection(self):
        from job_engine.services.collection import CollectionService
        return self._get("collection", lambda: CollectionService(self.db, self.http(), self.settings))

    def crawler(self):
        from job_engine.services.career_crawl import CareerCrawlService
        return self._get("crawler", lambda: CareerCrawlService(self.db, self.settings))

    def maintenance(self):
        from job_engine.services.job_maintenance import JobMaintenanceService
        return self._get("maintenance", lambda: JobMaintenanceService(self.db, self.settings))

    def matching(self):
        from job_engine.services.matching import MatchingService
        return self._get("matching", lambda: MatchingService(self.db, self.settings))

    def mailer(self):
        return self._get("mailer", lambda: None)  # None = real SmtpMailer inside reports service


@dataclass
class PipelineContext:
    db: Database
    settings: Settings
    services: PipelineServices
    options: PipelineOptions
    trigger: str
    run_id: uuid.UUID
    started_at: datetime
    now: datetime
    report_id: uuid.UUID | None = None


@dataclass
class StageResult:
    stage: str
    status: StageStatus
    attempts: int
    duration_ms: int
    message: str | None
    counts: dict[str, Any]
    error: str | None = None


@dataclass
class RunResult:
    run_id: uuid.UUID
    status: RunStatus
    stages: list[StageResult]
    message: str

    @property
    def exit_code(self) -> int:
        return {RunStatus.SUCCEEDED: 0, RunStatus.PARTIALLY_SUCCEEDED: 3}.get(self.status, 1)


def overall_status(results: list[StageResult]) -> RunStatus:
    ran = [r for r in results if r.status != StageStatus.SKIPPED]
    if not ran or all(r.status == StageStatus.SUCCEEDED for r in ran):
        return RunStatus.SUCCEEDED
    if all(r.status == StageStatus.FAILED for r in ran):
        return RunStatus.FAILED
    return RunStatus.PARTIALLY_SUCCEEDED


def _now() -> datetime:
    return datetime.now(timezone.utc)


class PipelineLock:
    """Session-level advisory lock on a dedicated connection."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self._conn = None

    def acquire(self) -> bool:
        self._conn = self.db.engine.connect()
        got = bool(self._conn.execute(select(func.pg_try_advisory_lock(LOCK_KEY))).scalar())
        self._conn.commit()
        if not got:
            self._conn.close()
            self._conn = None
        return got

    def release(self) -> None:
        if self._conn is not None:
            try:
                self._conn.execute(select(func.pg_advisory_unlock(LOCK_KEY)))
                self._conn.commit()
            finally:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> PipelineLock:
        if not self.acquire():
            raise PipelineBusyError("Another pipeline run is in progress (advisory lock held)")
        return self

    def __exit__(self, *exc: object) -> None:
        self.release()


def lock_held(db: Database) -> bool:
    with db.engine.connect() as conn:
        return bool(conn.execute(text(
            # pg_locks is cluster-wide: only count the lock in *this* database
            "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted "
            "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
            "AND ((classid::bigint << 32) | objid::bigint) = :k)"), {"k": LOCK_KEY}).scalar())


class DailyPipeline:
    def __init__(self, db: Database, settings: Settings, *, services: PipelineServices | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 stage_functions: dict[str, st.StageFn] | None = None) -> None:
        self.db, self.settings = db, settings
        self.services = services or PipelineServices(db, settings)
        self.sleep = sleep
        self.functions = stage_functions or st.STAGE_FUNCTIONS

    # ------------------------------------------------------------ selection
    def selected(self, options: PipelineOptions) -> dict[str, str | None]:
        """stage -> None (run) or the reason it is skipped."""
        for name in [*(options.stages or []), *options.skip]:
            if name not in PIPELINE_STAGES:
                raise ValueError(f"unknown stage {name!r}; stages: {', '.join(PIPELINE_STAGES)}")
        out: dict[str, str | None] = {}
        for name in PIPELINE_STAGES:
            if options.stages is not None and name not in options.stages:
                out[name] = "not selected (--stages)"
            elif name in options.skip:
                out[name] = "skipped by --skip"
            elif options.stages is None and not getattr(self.settings.pipeline.stages, name):
                out[name] = "disabled in config (pipeline.stages)"
            else:
                out[name] = None
        return out

    # ------------------------------------------------------------ run
    def run(self, options: PipelineOptions | None = None, *, trigger: str = "manual") -> RunResult:
        options = options or PipelineOptions()
        plan = self.selected(options)
        with PipelineLock(self.db):
            self.recover_interrupted()
            started = _now()
            run_id = self._start_record(trigger, options, started)
            ctx = PipelineContext(self.db, self.settings, self.services, options, trigger, run_id, started, started)
            results: list[StageResult] = []
            for position, name in enumerate(PIPELINE_STAGES):
                reason = plan[name]
                if reason is not None:
                    res = StageResult(name, StageStatus.SKIPPED, 0, 0, reason.capitalize(), {})
                    self._record_stage(run_id, position, res, None)
                else:
                    res = self._run_stage(ctx, position, name)
                results.append(res)
                logger.info("Pipeline stage %s: %s%s", name, res.status.value,
                            f" - {res.message}" if res.message else "")
            return self._finish(run_id, started, results)

    def _run_stage(self, ctx: PipelineContext, position: int, name: str) -> StageResult:
        fn = self.functions[name]
        cfg = self.settings.pipeline
        stage_started = _now()
        self._record_stage(ctx.run_id, position, StageResult(name, StageStatus.RUNNING, 0, 0, None, {}),
                           stage_started)
        attempt, error = 0, None
        outcome: st.StageOutcome | None = None
        t0 = time.monotonic()
        while attempt < cfg.max_attempts:
            attempt += 1
            ctx.now = _now()
            try:
                outcome = fn(ctx)
                error = None
                break
            except Exception as exc:  # isolate: record and continue with the next stage
                error = f"{type(exc).__name__}: {exc}"
                transient = is_transient(exc)
                logger.warning("Stage %s attempt %d failed (%s): %s", name, attempt,
                               "transient" if transient else "permanent", error)
                if not transient or attempt >= cfg.max_attempts:
                    if not transient:
                        logger.debug("Stage %s traceback", name, exc_info=True)
                    break
                self.sleep(cfg.retry_backoff_seconds * attempt)
        duration = int((time.monotonic() - t0) * 1000)
        if outcome is None:
            res = StageResult(name, StageStatus.FAILED, attempt, duration,
                              _advice(name, error), {}, error)
        else:
            res = StageResult(name, outcome.status, attempt, duration, outcome.message, _json(outcome.counts))
        self._record_stage(ctx.run_id, position, res, stage_started)
        return res

    # ------------------------------------------------------------ records
    def _start_record(self, trigger: str, options: PipelineOptions, started: datetime) -> uuid.UUID:
        with self.db.session() as s:
            run = PipelineRun(trigger=trigger, status=RunStatus.RUNNING, started_at=started, options=options.as_dict())
            s.add(run)
            s.flush()
            return run.id

    def _record_stage(self, run_id: uuid.UUID, position: int, res: StageResult, started: datetime | None) -> None:
        with self.db.session() as s:
            row = s.scalar(select(PipelineStageRun).where(PipelineStageRun.pipeline_run_id == run_id,
                                                          PipelineStageRun.stage == res.stage))
            if row is None:
                row = PipelineStageRun(pipeline_run_id=run_id, position=position, stage=res.stage)
                s.add(row)
            row.status = res.status
            row.attempts = res.attempts
            row.started_at = started
            row.message = res.message
            row.error = res.error
            row.counts = res.counts
            if res.status != StageStatus.RUNNING:
                row.finished_at = _now() if started else None
                row.duration_ms = res.duration_ms if started else None

    def _finish(self, run_id: uuid.UUID, started: datetime, results: list[StageResult]) -> RunResult:
        status = overall_status(results)
        by_status: dict[str, list[str]] = {}
        for r in results:
            by_status.setdefault(r.status.value, []).append(r.stage)
        problems = [f"{r.stage}: {r.message or r.error}" for r in results
                    if r.status in (StageStatus.FAILED, StageStatus.PARTIAL)]
        message = f"{status.value}: " + ", ".join(f"{k}={len(v)}" for k, v in by_status.items())
        if problems:
            message += " | " + " | ".join(problems)
        with self.db.session() as s:
            run = s.get(PipelineRun, run_id)
            run.status = status
            run.finished_at = _now()
            run.summary = {"stages": {r.stage: r.status.value for r in results}, "by_status": by_status}
            run.message = message
            record_execution(s, component=COMPONENT, operation="daily_run",
                             status=ExecutionStatus.SUCCEEDED if status == RunStatus.SUCCEEDED
                             else ExecutionStatus.FAILED, started_at=started,
                             records_processed=sum(r.status != StageStatus.SKIPPED for r in results),
                             error_message=None if status == RunStatus.SUCCEEDED else message[:2000],
                             metadata={"pipeline_run_id": str(run_id), "status": status.value})
        return RunResult(run_id, status, results, message)

    def recover_interrupted(self) -> int:
        """Runs left ``running`` by a killed process (we hold the lock, so none is live)."""
        with self.db.session() as s:
            stale = s.scalars(select(PipelineRun).where(PipelineRun.status == RunStatus.RUNNING)).all()
            for run in stale:
                run.status = RunStatus.FAILED
                run.finished_at = max(_now(), run.started_at)
                run.message = "Interrupted: the process stopped before the run finished. Rerun the pipeline."
                for stage in run.stages:
                    if stage.status == StageStatus.RUNNING:
                        stage.status = StageStatus.FAILED
                        stage.error = "Interrupted"
                        stage.finished_at = max(_now(), stage.started_at or _now())
            return len(stale)

    # ------------------------------------------------------------ dry run
    def plan(self, options: PipelineOptions | None = None) -> list[dict[str, Any]]:
        """What a run would do, from the database only (no network, no writes)."""
        from job_engine.services import reports as report_svc
        from job_engine.services.candidate_profiles import ProfileNotFoundError, default_profile

        options = options or PipelineOptions()
        selected = self.selected(options)
        cfg = self.settings.pipeline
        out: list[dict[str, Any]] = []
        with self.db.session() as s:
            try:
                profile = default_profile(s)
            except ProfileNotFoundError:
                profile = None
            pending = s.scalar(select(func.count()).select_from(JobMatchTask).where(
                JobMatchTask.candidate_profile_id == profile.id, JobMatchTask.status == MatchTaskStatus.PENDING)) \
                if profile else 0
            ats_sources = sum(len(self.services.collection().select_sources(s, options.source_ids or None, p))
                              for p in (options.providers or cfg.ats_providers or [None]))
            crawl_sources = len(self.services.crawler().select_sources(s, options.source_ids or None))
            sent_today = report_svc.todays_sent_report(s, self.settings, _now()) is not None
            profile_name = profile.full_name if profile else None
            s.rollback()
        email_problems = validate_config(self.settings.email, self.settings.email_credentials)
        notes = {
            "discovery": f"directories {cfg.directory_sources}, probe up to {cfg.detection_limit} companies",
            "search": "search providers from search.enabled_providers",
            "ats": f"{ats_sources} verified ATS source(s)",
            "crawl": f"{crawl_sources} verified career-page source(s)",
            "normalize": f"up to {cfg.normalize_max_batches} batches",
            "lifecycle": "summarize changes and source health",
            "screening": f"profile: {profile_name}" if profile_name else "no single active profile -> skipped",
            "matching": f"{pending} pending task(s); Claude CLI "
                        f"{'available' if self.services.matching().cli.available() else 'NOT available'}",
            "report": f"workbook in {self.settings.reports_directory}",
            "email": ("already sent today -> skipped" if sent_today and not options.force_email
                      else "ready" if not email_problems else "not configured: " + "; ".join(email_problems)),
        }
        for name in PIPELINE_STAGES:
            out.append({"stage": name, "title": st.STAGE_TITLES[name],
                        "action": "skip" if selected[name] else "run",
                        "detail": selected[name] or notes[name]})
        return out


def _advice(stage: str, error: str | None) -> str:
    hint = {
        "ats": "Check network access; rerun with: python scripts/run_pipeline.py --stages ats,report,email",
        "crawl": "Rerun with: python scripts/run_pipeline.py --stages crawl,report,email",
        "matching": "Pending tasks are kept; rerun with: python scripts/run_pipeline.py --stages matching",
        "report": "Check disk space/permissions for reports/; rerun with --stages report,email",
        "email": "Check: python scripts/reports.py email-status; resend with --stages email",
    }.get(stage, f"Rerun with: python scripts/run_pipeline.py --stages {stage}")
    return f"{(error or 'failed')[:500]}. {hint}"


def _json(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [_json(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if hasattr(value, "value") and not isinstance(value, int | float | str | bool):
        return value.value
    return value


def recent_runs(db: Database, limit: int = 10) -> list[PipelineRun]:
    from sqlalchemy.orm import selectinload
    with db.session() as s:
        runs = s.scalars(select(PipelineRun).options(selectinload(PipelineRun.stages))
                         .order_by(PipelineRun.started_at.desc()).limit(limit)).all()
        s.expunge_all()
        return list(runs)


def run_dict(run: PipelineRun) -> dict[str, Any]:
    return {"id": str(run.id), "trigger": run.trigger, "status": run.status.value, "started_at": run.started_at,
            "finished_at": run.finished_at, "message": run.message, "options": run.options, "summary": run.summary,
            "stages": [{"stage": s.stage, "position": s.position, "status": s.status.value, "attempts": s.attempts,
                        "started_at": s.started_at, "finished_at": s.finished_at, "duration_ms": s.duration_ms,
                        "counts": s.counts, "message": s.message, "error": s.error} for s in run.stages]}
