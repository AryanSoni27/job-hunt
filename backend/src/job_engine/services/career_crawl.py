"""Crawl registered custom careers pages and persist jobs (M7).

Only ``career_page`` sources that are active and verified, of active verified
companies, are crawled (``pending_review`` discoveries never are). Jobs go through
the common ``ingest_jobs`` pipeline; each source is its own transaction, so one
site's failure never affects another. Blocked / robots / JS-required outcomes are
recorded on the source (``last_crawl_status``, ``last_error``) and never retried
around. A failed crawl never changes any job.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from job_engine.config.settings import Settings
from job_engine.crawler.crawler import CareerCrawler, CrawlResult
from job_engine.crawler.render import PlaywrightRenderer, Renderer, playwright_available
from job_engine.database.connection import Database
from job_engine.http_client import HttpClient
from job_engine.models.company import Company, CompanyCareerSource
from job_engine.models.enums import (
    CareerSourceType,
    CrawlStatus,
    DiscoveryRunType,
    ExecutionStatus,
    ReviewStatus,
    RunStatus,
)
from job_engine.models.job_history import JobDiscoveryRun
from job_engine.services.execution_log import record_execution
from job_engine.services.job_ingest import ingest_jobs
from job_engine.services.pipeline import after_ingest
from job_engine.services.safe_fetch import Resolver, SafeFetcher, system_resolver

logger = logging.getLogger(__name__)

COMPONENT = "career_crawler"
OK_STATUSES = (CrawlStatus.SUCCEEDED, CrawlStatus.EMPTY)


class CrawlNotAllowedError(RuntimeError):
    """Another crawl run is active."""


@dataclass
class SourceCrawlReport:
    source_id: str | None
    company: str | None
    url: str
    status: str = "pending"
    jobs: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    reopened: int = 0
    expired: int = 0
    duplicates_linked: int = 0
    duplicate_candidates: int = 0
    pages_fetched: int = 0
    pages_rendered: int = 0
    reason: str | None = None
    crawl: dict[str, Any] = field(default_factory=dict)
    sample_jobs: list[dict[str, Any]] = field(default_factory=list)  # dry runs / previews


@dataclass
class CrawlRunReport:
    run_id: str | None
    dry_run: bool
    status: str
    sources: list[SourceCrawlReport] = field(default_factory=list)

    def totals(self) -> dict[str, int]:
        keys = ("jobs", "inserted", "updated", "unchanged", "reopened", "expired", "duplicates_linked",
                "duplicate_candidates", "pages_fetched", "pages_rendered")
        totals = {k: sum(getattr(s, k) for s in self.sources) for k in keys}
        totals["sources_ok"] = sum(s.status in [c.value for c in OK_STATUSES] for s in self.sources)
        totals["sources_not_ok"] = len(self.sources) - totals["sources_ok"]
        return totals

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "totals": self.totals()}


def _sample(result: CrawlResult, limit: int = 10) -> list[dict[str, Any]]:
    return [{"title": j.title, "location": j.location, "source_url": j.source_url,
             "application_url": j.application_url, "external_job_id": j.external_job_id,
             "employment_type": j.employment_type.value if j.employment_type else None,
             "posted_at": j.posted_at.isoformat() if j.posted_at else None,
             "extraction": (j.raw_data or {}).get("extraction")} for j in result.jobs[:limit]]


class CareerCrawlService:
    def __init__(self, db: Database, settings: Settings, *, http: HttpClient | None = None,
                 resolver: Resolver = system_resolver,
                 renderer_factory: Callable[[SafeFetcher], Renderer | None] | None = None) -> None:
        self.db = db
        self.settings = settings
        self.config = settings.crawler
        self._http = http
        self.resolver = resolver
        self.renderer_factory = renderer_factory if renderer_factory is not None else self._default_renderer

    # ------------------------------------------------------------- wiring ---
    def _client(self) -> HttpClient:
        if self._http is not None:
            return self._http
        http_config = self.settings.http.model_copy(update={
            "per_host_delay_seconds": max(self.config.request_delay_seconds,
                                          self.settings.http.per_host_delay_seconds),
            "timeout_seconds": self.config.timeout_seconds,
            "max_retries": self.config.max_retries,
            "max_response_bytes": self.config.max_page_bytes,
        })
        return HttpClient(http_config)

    def _default_renderer(self, fetcher: SafeFetcher) -> Renderer | None:
        if not self.config.js_rendering or not playwright_available():
            return None
        return PlaywrightRenderer(fetcher, user_agent=self.settings.http.user_agent,
                                  timeout_seconds=self.config.render_timeout_seconds,
                                  max_bytes=self.config.max_page_bytes)

    def _crawler(self) -> tuple[CareerCrawler, Callable[[], None]]:
        """A fresh crawler per run (own robots cache and per-host pacing)."""
        http = self._client()
        fetcher = SafeFetcher(http, resolver=self.resolver, max_redirects=self.config.max_redirects,
                              max_page_bytes=self.config.max_page_bytes)
        renderer = self.renderer_factory(fetcher)

        def close() -> None:
            if renderer is not None:
                renderer.close()
            if self._http is None:
                http.close()

        return CareerCrawler(fetcher, self.config, renderer), close

    # ---------------------------------------------------------- selection ---
    def select_sources(self, session: Session, source_ids: list[uuid.UUID] | None = None,
                       company_id: uuid.UUID | None = None) -> list[CompanyCareerSource]:
        stmt = (
            select(CompanyCareerSource)
            .join(Company, CompanyCareerSource.company_id == Company.id)
            .options(joinedload(CompanyCareerSource.company))
            .where(
                CompanyCareerSource.source_type == CareerSourceType.CAREER_PAGE,
                CompanyCareerSource.is_active.is_(True),
                CompanyCareerSource.review_status == ReviewStatus.VERIFIED,
                Company.is_active.is_(True),
                Company.review_status == ReviewStatus.VERIFIED,
            )
            # least recently checked first, so a capped run rotates through sources
            .order_by(CompanyCareerSource.last_checked_at.asc().nulls_first(),
                      CompanyCareerSource.created_at)
        )
        if source_ids:
            stmt = stmt.where(CompanyCareerSource.id.in_(source_ids))
        if company_id:
            stmt = stmt.where(CompanyCareerSource.company_id == company_id)
        return list(session.scalars(stmt).unique().all())

    def active_run(self, session: Session) -> JobDiscoveryRun | None:
        cutoff = datetime.now(timezone.utc) - timedelta(hours=self.settings.collection.stale_run_hours)
        return session.scalar(select(JobDiscoveryRun).where(
            JobDiscoveryRun.status == RunStatus.RUNNING,
            JobDiscoveryRun.run_type == DiscoveryRunType.CAREER_CRAWL,
            JobDiscoveryRun.started_at > cutoff).limit(1))

    # ------------------------------------------------------------ preview ---
    def preview_url(self, url: str, rules: dict[str, Any] | None = None) -> SourceCrawlReport:
        """Crawl a URL given explicitly by the user. Writes nothing."""
        crawler, close = self._crawler()
        try:
            result = crawler.crawl(url, rules)
        finally:
            close()
        return self._report(None, None, url, result, sample=True)

    def dry_run(self, *, source_ids: list[uuid.UUID] | None = None, company_id: uuid.UUID | None = None,
                limit: int | None = None) -> CrawlRunReport:
        with self.db.session() as session:
            targets = [(str(s.id), s.company.name, s.source_url, dict(s.crawl_rules or {}))
                       for s in self.select_sources(session, source_ids, company_id)]
            session.rollback()
        targets = targets[:min(limit or self.config.max_dry_run_sources, self.config.max_dry_run_sources)]
        report = CrawlRunReport(run_id=None, dry_run=True, status="running")
        crawler, close = self._crawler()
        try:
            for source_id, company, url, rules in targets:
                report.sources.append(self._safe_crawl(crawler, source_id, company, url, rules, sample=True)[0])
        finally:
            close()
        report.status = _overall_status(report)
        return report

    # ---------------------------------------------------------------- run ---
    def start_run(self, *, source_ids: list[uuid.UUID] | None = None,
                  company_id: uuid.UUID | None = None) -> uuid.UUID:
        with self.db.session() as session:
            if (active := self.active_run(session)) is not None:
                raise CrawlNotAllowedError(f"Crawl run {active.id} is still running")
            run = JobDiscoveryRun(id=uuid.uuid4(), run_type=DiscoveryRunType.CAREER_CRAWL,
                                  run_metadata={"kind": COMPONENT,
                                                "source_ids": [str(s) for s in source_ids or []],
                                                "company_id": str(company_id) if company_id else None})
            session.add(run)
            return run.id

    def run(self, *, source_ids: list[uuid.UUID] | None = None, company_id: uuid.UUID | None = None,
            dry_run: bool = False, limit: int | None = None) -> CrawlRunReport:
        if dry_run:
            return self.dry_run(source_ids=source_ids, company_id=company_id, limit=limit)
        run_id = self.start_run(source_ids=source_ids, company_id=company_id)
        return self.execute_run(run_id, source_ids=source_ids, company_id=company_id, limit=limit)

    def execute_run(self, run_id: uuid.UUID, *, source_ids: list[uuid.UUID] | None = None,
                    company_id: uuid.UUID | None = None, limit: int | None = None) -> CrawlRunReport:
        report = CrawlRunReport(run_id=str(run_id), dry_run=False, status="running")
        crawler, close = None, None
        try:
            with self.db.session() as session:
                targets = [(s.id, s.company.name, s.source_url, dict(s.crawl_rules or {}))
                           for s in self.select_sources(session, source_ids, company_id)]
            cap = min(limit or self.config.max_sources_per_run, self.config.max_sources_per_run)
            crawler, close = self._crawler()
            for source_id, company, url, rules in targets[:cap]:
                started = datetime.now(timezone.utc)
                item, result = self._safe_crawl(crawler, str(source_id), company, url, rules)
                self._persist(run_id, source_id, item, result, started)
                report.sources.append(item)
            report.status = _overall_status(report)
        except Exception as exc:  # never leave the run stuck in "running"
            logger.exception("Crawl run %s aborted", run_id)
            report.status = RunStatus.FAILED.value
            self._finish_run(run_id, report, error=f"Run aborted: {type(exc).__name__}: {str(exc)[:300]}")
            raise
        finally:
            if close is not None:
                close()
        self._finish_run(run_id, report)
        logger.info("Crawl run %s finished: %s %s", run_id, report.status, report.totals())
        return report

    # ---------------------------------------------------------- internals ---
    def _safe_crawl(self, crawler: CareerCrawler, source_id: str | None, company: str | None, url: str,
                    rules: dict[str, Any], *, sample: bool = False) -> tuple[SourceCrawlReport, CrawlResult]:
        try:
            result = crawler.crawl(url, rules)
        except Exception as exc:  # one site must never stop the others
            logger.exception("Crawling %s failed unexpectedly", url)
            result = CrawlResult(start_url=url, status=CrawlStatus.FAILED,
                                 reason=f"Unexpected error: {type(exc).__name__}: {str(exc)[:300]}")
        return self._report(source_id, company, url, result, sample=sample), result

    @staticmethod
    def _report(source_id: str | None, company: str | None, url: str, result: CrawlResult,
                *, sample: bool) -> SourceCrawlReport:
        return SourceCrawlReport(
            source_id=source_id, company=company, url=url, status=result.status.value,
            jobs=len(result.jobs), pages_fetched=result.pages_fetched,
            pages_rendered=result.pages_rendered, reason=result.reason, crawl=result.summary(),
            sample_jobs=_sample(result) if sample else [])

    def _persist(self, run_id: uuid.UUID, source_id: uuid.UUID, item: SourceCrawlReport,
                 result: CrawlResult, started: datetime) -> None:
        status = result.status
        try:
            with self.db.session() as session:
                source = session.get(CompanyCareerSource, source_id)
                now = datetime.now(timezone.utc)
                stats = None
                post: dict[str, Any] = {}
                if result.jobs:  # partial results of a blocked crawl are still real observations
                    stats = ingest_jobs(session, source, result.jobs, seen_at=started, discovery_run_id=run_id)
                    item.inserted, item.updated = stats.inserted, stats.updated
                    item.unchanged, item.reopened = stats.unchanged, stats.reopened
                    post = after_ingest(session, source, stats, started, self.settings,
                                        complete=result.complete, run_id=run_id)
                    item.expired = post["lifecycle"]["expired"]
                    item.duplicates_linked = post.get("dedupe", {}).get("linked", 0)
                    item.duplicate_candidates = post.get("dedupe", {}).get("candidates", 0)
                source.last_checked_at = now
                source.last_crawl_status = status
                if status in OK_STATUSES:
                    source.last_successful_fetch_at = now
                    source.last_error = None
                else:
                    source.last_error = f"{status.value}: {result.reason or ''}"[:2000]
                record_execution(
                    session, component=COMPONENT, operation="crawl:career_page",
                    status=ExecutionStatus.SUCCEEDED if status in OK_STATUSES else ExecutionStatus.FAILED,
                    started_at=started, records_processed=len(result.jobs),
                    error_message=None if status in OK_STATUSES else f"{status.value}: {result.reason}",
                    metadata={"run_id": str(run_id), "source_id": str(source_id),
                              **result.summary(), **(stats.as_dict() if stats else {}), **post},
                )
        except Exception as exc:
            logger.exception("Persisting crawl of source %s failed", source_id)
            item.status = CrawlStatus.FAILED.value
            item.reason = f"persistence failed: {type(exc).__name__}: {str(exc)[:300]}"
            item.inserted = item.updated = item.unchanged = item.reopened = 0
            with self.db.session() as session:
                source = session.get(CompanyCareerSource, source_id)
                if source is not None:
                    source.last_checked_at = datetime.now(timezone.utc)
                    source.last_crawl_status = CrawlStatus.FAILED
                    source.last_error = item.reason[:2000]

    def _finish_run(self, run_id: uuid.UUID, report: CrawlRunReport, error: str | None = None) -> None:
        totals = report.totals()
        problems = [f"{s.url}: {s.status}" for s in report.sources if s.status not in
                    [c.value for c in OK_STATUSES]]
        with self.db.session() as session:
            run = session.get(JobDiscoveryRun, run_id)
            run.status = RunStatus(report.status)
            run.completed_at = max(datetime.now(timezone.utc), run.started_at)  # DB clock set started_at; never earlier
            run.companies_processed = len({s.company for s in report.sources})
            run.sources_processed = len(report.sources)
            run.jobs_discovered = totals["jobs"]
            run.jobs_inserted = totals["inserted"]
            run.jobs_updated = totals["updated"]
            run.jobs_failed = sum(s.crawl.get("skipped", 0) for s in report.sources)
            run.error_summary = error or ("; ".join(problems)[:4000] or None)
            run.run_metadata = {**run.run_metadata, "totals": totals,
                                "statuses": {s.source_id: s.status for s in report.sources}}


def _overall_status(report: CrawlRunReport) -> str:
    if not report.sources:
        return RunStatus.SUCCEEDED.value
    ok = sum(s.status in [c.value for c in OK_STATUSES] for s in report.sources)
    if ok == len(report.sources):
        return RunStatus.SUCCEEDED.value
    if ok == 0:
        return RunStatus.FAILED.value
    return RunStatus.PARTIALLY_SUCCEEDED.value
