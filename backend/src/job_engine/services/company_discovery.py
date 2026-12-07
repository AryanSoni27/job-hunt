"""Company discovery runs: CSV import, public directory sources and careers/ATS
detection. Records ``job_discovery_runs`` (company_* run types) and
``system_execution_logs``. Never collects job listings.

Dry runs execute the same logic inside a transaction that is rolled back, so the
report shows exactly what would change.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import exists, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from job_engine.config.settings import Settings
from job_engine.database.connection import Database
from job_engine.discovery import CandidateBatch, get_discovery_source
from job_engine.discovery.csv_import import parse_company_csv
from job_engine.http_client import HttpClient, HttpError
from job_engine.models import Company, CompanyCareerSource, JobDiscoveryRun
from job_engine.models.enums import (
    DiscoveryRunType,
    DiscoverySource,
    ExecutionStatus,
    ReviewStatus,
    RunStatus,
)
from job_engine.services.career_detection import CareerDetector, DetectionOutcome
from job_engine.services.company_registry import CandidateOutcome, add_career_source, upsert_candidate
from job_engine.services.execution_log import record_execution
from job_engine.services.safe_fetch import Resolver, SafeFetcher, system_resolver

logger = logging.getLogger(__name__)
COMPONENT = "company_discovery"


class UnknownDiscoverySourceError(LookupError):
    pass


@dataclass(frozen=True)
class DetectionTarget:
    company_id: uuid.UUID
    name: str
    domain: str | None
    careers_url: str | None


@dataclass
class DiscoveryReport:
    run_type: str
    source_name: str
    dry_run: bool
    run_id: str | None = None
    status: str = "running"
    items: list[dict[str, Any]] = field(default_factory=list)
    rejected: list[dict[str, str]] = field(default_factory=list)
    truncated: bool = False
    error: str | None = None

    def counts(self) -> dict[str, int]:
        counter = Counter(item.get("action") or item.get("status") for item in self.items)
        counter["rejected_rows"] = len(self.rejected)
        counter["sources_created"] = sum(
            1 for item in self.items for s in item.get("sources", []) if s.get("status") == "created")
        return dict(counter)

    def as_dict(self, max_items: int = 500) -> dict[str, Any]:
        data = asdict(self)
        data["items"] = data["items"][:max_items]
        data["rejected"] = data["rejected"][:max_items]
        data["counts"] = self.counts()
        return data


class CompanyDiscoveryService:
    def __init__(self, db: Database, http: HttpClient, settings: Settings,
                 resolver: Resolver = system_resolver) -> None:
        self.db = db
        self.http = http
        self.settings = settings
        self.config = settings.discovery
        self.resolver = resolver

    # ------------------------------------------------------------ imports ---
    def import_csv(self, text: str, *, filename: str, dry_run: bool = False,
                   mark_verified: bool = False) -> DiscoveryReport:
        """Import a user-provided CSV. Rows become ``pending_review`` unless the
        caller explicitly vouches for the list with ``mark_verified``."""
        if len(text.encode("utf-8")) > self.config.max_csv_bytes:
            raise ValueError(f"CSV is larger than {self.config.max_csv_bytes} bytes")
        source_name = f"csv:{filename}"[:100]
        batch = parse_company_csv(text, source_name=source_name, max_rows=self.config.max_csv_rows)
        return self._process(batch, run_type=DiscoveryRunType.COMPANY_IMPORT,
                             discovery_source=DiscoverySource.CSV_IMPORT, source_name=source_name,
                             review_status=(ReviewStatus.VERIFIED if mark_verified
                                            else ReviewStatus.PENDING_REVIEW),
                             dry_run=dry_run)

    def run_directory(self, key: str, *, limit: int | None = None,
                      dry_run: bool = False) -> DiscoveryReport:
        source = get_discovery_source(key)
        if source is None:
            raise UnknownDiscoverySourceError(key)
        limit = min(limit or self.config.directory_default_limit, self.config.directory_max_limit)
        report = DiscoveryReport(DiscoveryRunType.COMPANY_DISCOVERY.value, key, dry_run)
        try:
            batch = source.discover(self.http, limit)
        except HttpError as exc:
            report.status, report.error = RunStatus.FAILED.value, f"{type(exc).__name__}: {exc}"
            if not dry_run:
                self._record_failed_run(DiscoveryRunType.COMPANY_DISCOVERY, key, report.error)
            return report
        return self._process(batch, run_type=DiscoveryRunType.COMPANY_DISCOVERY,
                             discovery_source=source.discovery_source, source_name=key,
                             review_status=ReviewStatus.PENDING_REVIEW, dry_run=dry_run)

    def _process(self, batch: CandidateBatch, *, run_type: DiscoveryRunType,
                 discovery_source: DiscoverySource, source_name: str,
                 review_status: ReviewStatus, dry_run: bool) -> DiscoveryReport:
        report = DiscoveryReport(run_type.value, source_name, dry_run,
                                 rejected=batch.rejected, truncated=batch.truncated)
        started = datetime.now(timezone.utc)
        run_id = None if dry_run else self._start_run(run_type, {"source": source_name})
        report.run_id = str(run_id) if run_id else None

        session = self.db.session_factory()
        try:
            for candidate in batch.candidates:
                try:
                    with session.begin_nested():
                        outcome = upsert_candidate(
                            session, candidate, discovery_source=discovery_source,
                            source_name=source_name, review_status=review_status, run_id=run_id)
                except SQLAlchemyError as exc:  # isolate one bad candidate
                    outcome = CandidateOutcome(candidate.source_reference, candidate.name, "failed",
                                               reasons=[f"{type(exc).__name__}: {str(exc)[:200]}"])
                report.items.append(asdict(outcome))
            if dry_run:
                session.rollback()
            else:
                session.commit()
        except Exception as exc:
            session.rollback()
            report.status, report.error = RunStatus.FAILED.value, f"{type(exc).__name__}: {str(exc)[:300]}"
            logger.exception("Company discovery %s failed", source_name)
        finally:
            session.close()

        if report.status != RunStatus.FAILED.value:
            failed = report.counts().get("failed", 0)
            report.status = (RunStatus.PARTIALLY_SUCCEEDED.value if failed
                             else RunStatus.SUCCEEDED.value)
        if run_id:
            self._finish_run(run_id, report, started, operation=f"{run_type.value}:{source_name}")
        return report

    # ----------------------------------------------------- careers detection ---
    def detection_candidates(self, session: Session, *, company_ids: list[uuid.UUID] | None,
                             limit: int, include_with_sources: bool) -> list[Company]:
        stmt = (select(Company)
                .where(Company.is_active.is_(True),
                       Company.review_status != ReviewStatus.REJECTED,
                       or_(Company.website_domain.is_not(None), Company.careers_url.is_not(None)))
                .order_by(Company.created_at)
                .limit(limit))
        if company_ids:
            stmt = stmt.where(Company.id.in_(company_ids))
        if not include_with_sources:
            stmt = stmt.where(~exists().where(CompanyCareerSource.company_id == Company.id))
        return list(session.scalars(stmt))

    def prepare_detection(self, *, company_ids: list[uuid.UUID] | None = None,
                          limit: int | None = None,
                          include_with_sources: bool = False) -> list[DetectionTarget]:
        limit = min(limit or self.config.detection_batch_limit, self.config.detection_batch_limit)
        with self.db.session() as session:
            return [DetectionTarget(c.id, c.name, c.website_domain, c.careers_url) for c in
                    self.detection_candidates(
                        session, company_ids=company_ids, limit=limit,
                        include_with_sources=include_with_sources or bool(company_ids))]

    def start_detection_run(self, targets: list[DetectionTarget]) -> uuid.UUID:
        return self._start_run(DiscoveryRunType.CAREER_DETECTION,
                               {"company_ids": [str(t.company_id) for t in targets]})

    def detect_careers(self, *, company_ids: list[uuid.UUID] | None = None,
                       limit: int | None = None, dry_run: bool = False,
                       include_with_sources: bool = False) -> DiscoveryReport:
        targets = self.prepare_detection(company_ids=company_ids, limit=limit,
                                         include_with_sources=include_with_sources)
        run_id = None if dry_run else self.start_detection_run(targets)
        return self.execute_detection(targets, run_id=run_id, dry_run=dry_run)

    def execute_detection(self, targets: list[DetectionTarget], *, run_id: uuid.UUID | None,
                          dry_run: bool) -> DiscoveryReport:
        report = DiscoveryReport(DiscoveryRunType.CAREER_DETECTION.value, "career_detection",
                                 dry_run, run_id=str(run_id) if run_id else None)
        started = datetime.now(timezone.utc)
        detector = CareerDetector(SafeFetcher(self.http, resolver=self.resolver),
                                  career_paths=self.config.career_paths,
                                  max_pages=self.config.detection_max_pages_per_company)
        for target in targets:
            item: dict[str, Any] = {"company_id": str(target.company_id), "name": target.name}
            try:
                outcome = detector.detect(domain=target.domain, careers_url=target.careers_url)
            except Exception as exc:  # isolate unexpected failures per company
                outcome = DetectionOutcome(status="failed",
                                           error=f"{type(exc).__name__}: {str(exc)[:200]}")
            item.update(outcome.as_dict())
            item["sources"] = [] if dry_run else self._store_detection(target.company_id, outcome)
            report.items.append(item)

        failed = sum(1 for i in report.items if i["status"] == "failed")
        report.status = (RunStatus.FAILED.value if report.items and failed == len(report.items)
                         else RunStatus.PARTIALLY_SUCCEEDED.value if failed
                         else RunStatus.SUCCEEDED.value)
        if run_id:
            self._finish_run(run_id, report, started, operation="career_detection")
        return report

    def _store_detection(self, company_id: uuid.UUID, outcome: DetectionOutcome) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        try:
            with self.db.session() as session:
                company = session.get(Company, company_id)
                details = {"method": outcome.method, "pages_fetched": outcome.pages_fetched,
                           "notes": outcome.notes[:5]}
                if outcome.boards:
                    # One unambiguous board on a verified company is trusted; anything
                    # else waits for review.
                    trusted = (len(outcome.boards) == 1 and
                               company.review_status == ReviewStatus.VERIFIED)
                    for board in outcome.boards:
                        result = add_career_source(
                            session, company, board=board, method=outcome.method or "detected",
                            review_status=ReviewStatus.VERIFIED if trusted else ReviewStatus.PENDING_REVIEW,
                            details={**details, "matched_url": board.matched_url,
                                     "boards_found": len(outcome.boards)})
                        results.append(result.as_dict())
                    if company.careers_url is None:
                        company.careers_url = outcome.boards[0].source_url
                elif outcome.career_page:
                    result = add_career_source(session, company, url=outcome.career_page,
                                               method=outcome.method or "careers_path",
                                               review_status=ReviewStatus.PENDING_REVIEW,
                                               details=details)
                    results.append(result.as_dict())
                    if company.careers_url is None:
                        company.careers_url = outcome.career_page
        except SQLAlchemyError as exc:
            results.append({"status": "failed", "message": f"{type(exc).__name__}: {str(exc)[:200]}"})
        return results

    # -------------------------------------------------------------- runs ---
    def _start_run(self, run_type: DiscoveryRunType, metadata: dict[str, Any]) -> uuid.UUID:
        with self.db.session() as session:
            run = JobDiscoveryRun(id=uuid.uuid4(), run_type=run_type,
                                  run_metadata={"kind": COMPONENT, **metadata})
            session.add(run)
            return run.id

    def _finish_run(self, run_id: uuid.UUID, report: DiscoveryReport, started: datetime,
                    *, operation: str) -> None:
        counts = report.counts()
        problems = [f"{i.get('name')}: {(i.get('reasons') or [i.get('error')])[0]}"
                    for i in report.items if (i.get("action") or i.get("status")) == "failed"]
        with self.db.session() as session:
            run = session.get(JobDiscoveryRun, run_id)
            run.status = RunStatus(report.status)
            run.completed_at = max(datetime.now(timezone.utc), run.started_at)  # DB clock set started_at; never earlier
            run.companies_processed = len(report.items)
            run.sources_processed = counts.get("sources_created", 0)
            run.error_summary = (report.error or "; ".join(problems))[:4000] or None
            run.run_metadata = {**run.run_metadata, "counts": counts, "truncated": report.truncated}
            record_execution(
                session, component=COMPONENT, operation=operation[:100],
                status=(ExecutionStatus.SUCCEEDED if report.status == RunStatus.SUCCEEDED.value
                        else ExecutionStatus.FAILED),
                started_at=started, records_processed=len(report.items),
                error_message=run.error_summary, metadata={"run_id": str(run_id), "counts": counts},
            )

    def _record_failed_run(self, run_type: DiscoveryRunType, source_name: str, error: str) -> None:
        started = datetime.now(timezone.utc)
        run_id = self._start_run(run_type, {"source": source_name})
        report = DiscoveryReport(run_type.value, source_name, False, str(run_id),
                                 status=RunStatus.FAILED.value, error=error)
        self._finish_run(run_id, report, started, operation=f"{run_type.value}:{source_name}")
