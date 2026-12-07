"""ATS job collection: fetch -> parse -> ingest, per career source, with run history.

Each source is processed in its own transaction; one failing source never stops
or rolls back the others. A failed fetch never changes any job's status.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from job_engine.ats import get_adapter, is_collectable
from job_engine.ats.base import (
    AtsAdapter,
    ParseResult,
    PayloadError,
    UnsupportedProviderError,
)
from job_engine.config.settings import Settings
from job_engine.database.connection import Database
from job_engine.http_client import HttpClient, HttpError
from job_engine.models.ats_provider import AtsProvider
from job_engine.models.company import Company, CompanyCareerSource
from job_engine.models.enums import DiscoveryRunType, ExecutionStatus, ReviewStatus, RunStatus
from job_engine.models.job_history import JobDiscoveryRun
from job_engine.services.execution_log import record_execution
from job_engine.services.job_ingest import ingest_jobs
from job_engine.services.pipeline import after_ingest

logger = logging.getLogger(__name__)

COMPONENT = "ats_collection"
COLLECTION_RUN_TYPES = (
    DiscoveryRunType.MANUAL,
    DiscoveryRunType.SCHEDULED,
    DiscoveryRunType.SINGLE_SOURCE,
    DiscoveryRunType.SINGLE_COMPANY,
)


class RunAlreadyActiveError(RuntimeError):
    pass


@dataclass
class SourceReport:
    source_id: str | None
    company: str | None
    provider: str
    board_identifier: str
    status: str = "pending"  # ok | failed
    fetched: int = 0
    skipped: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    reopened: int = 0
    expired: int = 0
    duplicates_linked: int = 0
    duplicate_candidates: int = 0
    error: str | None = None
    error_type: str | None = None


@dataclass
class CollectionReport:
    run_id: str | None
    dry_run: bool
    status: str
    sources: list[SourceReport] = field(default_factory=list)

    def totals(self) -> dict[str, int]:
        keys = ("fetched", "skipped", "inserted", "updated", "unchanged", "reopened", "expired",
                "duplicates_linked", "duplicate_candidates")
        totals = {k: sum(getattr(s, k) for s in self.sources) for k in keys}
        totals["sources_ok"] = sum(s.status == "ok" for s in self.sources)
        totals["sources_failed"] = sum(s.status == "failed" for s in self.sources)
        return totals

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "totals": self.totals()}


def describe_error(exc: BaseException) -> tuple[str, str]:
    if isinstance(exc, (HttpError, PayloadError, UnsupportedProviderError)):
        return type(exc).__name__, str(exc)
    return type(exc).__name__, f"Unexpected error: {str(exc)[:500]}"


class CollectionService:
    def __init__(self, db: Database, http: HttpClient, settings: Settings) -> None:
        self.db = db
        self.http = http
        self.settings = settings

    # --------------------------------------------------------- selection ---
    def select_sources(
        self,
        session: Session,
        source_ids: list[uuid.UUID] | None = None,
        provider: str | None = None,
    ) -> list[CompanyCareerSource]:
        """Active, verified ATS-board sources of active, verified companies whose
        provider has a collectable adapter (pending_review discoveries are never fetched)."""
        stmt = (
            select(CompanyCareerSource)
            .join(AtsProvider, CompanyCareerSource.ats_provider_id == AtsProvider.id)
            .join(Company, CompanyCareerSource.company_id == Company.id)
            .options(joinedload(CompanyCareerSource.company),
                     joinedload(CompanyCareerSource.ats_provider))
            .where(
                CompanyCareerSource.is_active.is_(True),
                AtsProvider.is_active.is_(True),
                CompanyCareerSource.board_identifier.is_not(None),
                CompanyCareerSource.review_status == ReviewStatus.VERIFIED,
                Company.is_active.is_(True),
                Company.review_status == ReviewStatus.VERIFIED,
            )
            .order_by(CompanyCareerSource.created_at)
        )
        if source_ids:
            stmt = stmt.where(CompanyCareerSource.id.in_(source_ids))
        if provider:
            stmt = stmt.where(AtsProvider.normalized_name == provider)
        sources = session.scalars(stmt).unique().all()
        # Unsupported providers (e.g. robots.txt-disallowed) are never fetched.
        return [s for s in sources if is_collectable(s.ats_provider.normalized_name)]

    # -------------------------------------------------------------- runs ---
    def ensure_no_active_run(self, session: Session) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=self.settings.collection.stale_run_hours)
        active = session.scalar(
            select(JobDiscoveryRun.id).where(
                JobDiscoveryRun.status == RunStatus.RUNNING,
                JobDiscoveryRun.run_type.in_(COLLECTION_RUN_TYPES),
                JobDiscoveryRun.started_at > cutoff,
            ).limit(1)
        )
        if active:
            raise RunAlreadyActiveError(f"Collection run {active} is still running")

    def start_run(
        self,
        *,
        run_type: DiscoveryRunType = DiscoveryRunType.MANUAL,
        source_ids: list[uuid.UUID] | None = None,
        provider: str | None = None,
    ) -> uuid.UUID:
        with self.db.session() as session:
            self.ensure_no_active_run(session)
            run = JobDiscoveryRun(
                id=uuid.uuid4(),
                run_type=run_type,
                run_metadata={
                    "kind": COMPONENT,
                    "source_ids": [str(s) for s in source_ids or []],
                    "provider": provider,
                },
            )
            session.add(run)
            return run.id

    def execute_run(
        self,
        run_id: uuid.UUID,
        *,
        source_ids: list[uuid.UUID] | None = None,
        provider: str | None = None,
    ) -> CollectionReport:
        report = CollectionReport(run_id=str(run_id), dry_run=False, status="running")
        try:
            with self.db.session() as session:
                targets = [
                    (s.id, s.company.name, s.ats_provider.normalized_name, s.board_identifier)
                    for s in self.select_sources(session, source_ids, provider)
                ]
            for source_id, company, provider_key, board in targets:
                report.sources.append(
                    self._collect_source(run_id, source_id, company, provider_key, board)
                )
            report.status = _overall_status(report)
        except Exception as exc:  # never leave a run stuck in "running"
            logger.exception("Collection run %s aborted", run_id)
            report.status = RunStatus.FAILED.value
            self._finish_run(run_id, report, error=f"Run aborted: {describe_error(exc)[1]}")
            raise
        self._finish_run(run_id, report)
        logger.info("Collection run %s finished: %s %s", run_id, report.status, report.totals())
        return report

    def run(
        self,
        *,
        source_ids: list[uuid.UUID] | None = None,
        provider: str | None = None,
        dry_run: bool = False,
        run_type: DiscoveryRunType = DiscoveryRunType.MANUAL,
    ) -> CollectionReport:
        if dry_run:
            return self.dry_run(source_ids=source_ids, provider=provider)
        run_id = self.start_run(run_type=run_type, source_ids=source_ids, provider=provider)
        return self.execute_run(run_id, source_ids=source_ids, provider=provider)

    # ----------------------------------------------------------- dry run ---
    def dry_run(
        self,
        *,
        source_ids: list[uuid.UUID] | None = None,
        provider: str | None = None,
        limit: int | None = None,
    ) -> CollectionReport:
        """Fetch and parse only. Writes nothing to the database."""
        with self.db.session() as session:
            sources = self.select_sources(session, source_ids, provider)
            targets = [(str(s.id), s.company.name, s.ats_provider.normalized_name,
                        s.board_identifier) for s in sources]
            session.rollback()
        if limit is not None:
            targets = targets[:limit]
        report = CollectionReport(run_id=None, dry_run=True, status="running")
        for source_id, company, provider_key, board in targets:
            report.sources.append(self.preview(provider_key, board, source_id=source_id,
                                               company=company))
        report.status = _overall_status(report)
        return report

    def preview(self, provider_key: str, board: str, *, source_id: str | None = None,
                company: str | None = None) -> SourceReport:
        """Fetch + parse one board without touching the database."""
        item = SourceReport(source_id, company, provider_key, board)
        adapter = get_adapter(provider_key)
        if adapter is None:
            item.status, item.error = "failed", f"No adapter for provider '{provider_key}'"
            return item
        try:
            parsed = adapter.collect(self.http, board)
        except Exception as exc:
            item.status = "failed"
            item.error_type, item.error = describe_error(exc)
            return item
        item.status, item.fetched, item.skipped = "ok", len(parsed.jobs), parsed.skipped
        return item

    # --------------------------------------------------------- internals ---
    def _collect_source(self, run_id: uuid.UUID, source_id: uuid.UUID, company: str,
                        provider_key: str, board: str) -> SourceReport:
        item = SourceReport(str(source_id), company, provider_key, board)
        adapter: AtsAdapter = get_adapter(provider_key)  # type: ignore[assignment]
        started = datetime.now(timezone.utc)
        try:
            parsed: ParseResult = adapter.collect(self.http, board)
        except Exception as exc:
            item.status = "failed"
            item.error_type, item.error = describe_error(exc)
            self._record_source_failure(source_id, item, started, run_id)
            return item

        item.fetched, item.skipped = len(parsed.jobs), parsed.skipped
        try:
            with self.db.session() as session:
                source = session.get(CompanyCareerSource, source_id)
                stats = ingest_jobs(session, source, parsed.jobs, seen_at=started,
                                    discovery_run_id=run_id)
                post = after_ingest(session, source, stats, started, self.settings,
                                    complete=parsed.complete and parsed.skipped == 0, run_id=run_id)
                now = datetime.now(timezone.utc)
                source.last_checked_at = now
                source.last_successful_fetch_at = now
                source.last_error = None
                record_execution(
                    session, component=COMPONENT, operation=f"collect:{provider_key}",
                    status=ExecutionStatus.SUCCEEDED, started_at=started,
                    records_processed=stats.received,
                    metadata={"run_id": str(run_id), "source_id": str(source_id),
                              "board": board, **stats.as_dict(), "skipped": parsed.skipped,
                              "parse_errors": parsed.errors, **post},
                )
        except Exception as exc:
            item.status = "failed"
            item.error_type, item.error = describe_error(exc)
            logger.exception("Persisting jobs for source %s failed", source_id)
            self._record_source_failure(source_id, item, started, run_id)
            return item

        item.status = "ok"
        item.inserted, item.updated = stats.inserted, stats.updated
        item.unchanged, item.reopened = stats.unchanged, stats.reopened
        item.expired = post["lifecycle"]["expired"]
        item.duplicates_linked = post.get("dedupe", {}).get("linked", 0)
        item.duplicate_candidates = post.get("dedupe", {}).get("candidates", 0)
        if parsed.skipped:
            logger.warning("%s/%s: %d postings skipped (%s)", provider_key, board,
                           parsed.skipped, "; ".join(parsed.errors))
        return item

    def _record_source_failure(self, source_id: uuid.UUID, item: SourceReport,
                               started: datetime, run_id: uuid.UUID) -> None:
        logger.warning("Source %s (%s/%s) failed: %s", source_id, item.provider,
                       item.board_identifier, item.error)
        with self.db.session() as session:
            source = session.get(CompanyCareerSource, source_id)
            if source is not None:
                source.last_checked_at = datetime.now(timezone.utc)
                source.last_error = f"{item.error_type}: {item.error}"[:2000]
            record_execution(
                session, component=COMPONENT, operation=f"collect:{item.provider}",
                status=ExecutionStatus.FAILED, started_at=started, records_processed=0,
                error_message=f"{item.error_type}: {item.error}",
                metadata={"run_id": str(run_id), "source_id": str(source_id),
                          "board": item.board_identifier},
            )

    def _finish_run(self, run_id: uuid.UUID, report: CollectionReport,
                    error: str | None = None) -> None:
        totals = report.totals()
        failures = [f"{s.provider}/{s.board_identifier}: {s.error_type}"
                    for s in report.sources if s.status == "failed"]
        with self.db.session() as session:
            run = session.get(JobDiscoveryRun, run_id)
            run.status = RunStatus(report.status)
            run.completed_at = max(datetime.now(timezone.utc), run.started_at)  # DB clock set started_at; never earlier
            run.companies_processed = len({s.company for s in report.sources})
            run.sources_processed = len(report.sources)
            run.jobs_discovered = totals["fetched"]
            run.jobs_inserted = totals["inserted"]
            run.jobs_updated = totals["updated"]
            run.jobs_failed = totals["skipped"]
            summary = "; ".join(failures)[:4000] or None
            run.error_summary = error or summary
            run.run_metadata = {**run.run_metadata, "totals": totals}


def _overall_status(report: CollectionReport) -> str:
    if not report.sources:
        return RunStatus.SUCCEEDED.value
    failed = sum(s.status == "failed" for s in report.sources)
    if failed == 0:
        return RunStatus.SUCCEEDED.value
    if failed == len(report.sources):
        return RunStatus.FAILED.value
    return RunStatus.PARTIALLY_SUCCEEDED.value
