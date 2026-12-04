"""Bounded, idempotent reprocessing of stored jobs (M8).

* ``normalize`` re-applies ``normalize_job`` to stored rows and updates the
  *derived* columns (normalized title, canonical URL, city/state/country, remote,
  employment type, experience, salary sanity, description text, content hash).
  Published values (title, location, source URL, external ID) are never rewritten.
  Every change is written to ``job_source_history`` (``normalized``).
* ``dedupe`` runs the layered duplicate detection company by company.

Modes: ``apply`` (commit each batch), ``dry_run`` (do the work, roll back each
batch) and ``report`` (compute and report only; no writes, nothing flushed).
Batches use keyset pagination over ids, each in its own transaction, so a
failure loses at most one batch and a re-run continues safely; running twice
changes nothing the second time.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select

from job_engine.config.settings import Settings
from job_engine.database.connection import Database
from job_engine.models.enums import JobChangeType, JobStatus
from job_engine.models.job import Job, JobDuplicate
from job_engine.models.job_history import JobSourceHistory
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.dedupe import DedupeStats, Deduplicator
from job_engine.services.job_ingest import job_values, json_safe
from job_engine.services.job_normalizer import normalize_job

logger = logging.getLogger(__name__)

MODES = ("apply", "dry_run", "report")
#: Derived columns that reprocessing may rewrite.
DERIVED_FIELDS = (
    "normalized_title", "canonical_url", "city", "state", "country", "remote_type", "employment_type",
    "experience_min_years", "experience_max_years", "salary_min", "salary_max", "salary_currency",
    "salary_period", "application_url", "description_text", "posted_at", "content_hash",
)
# Fields whose known value must never be erased by re-normalization.
_KEEP_IF_NONE = {"city", "state", "country", "employment_type", "experience_min_years",
                 "experience_max_years", "description_text", "canonical_url", "posted_at"}


@dataclass
class MaintenanceReport:
    operation: str
    mode: str
    batches: int = 0
    examined: int = 0
    changed: int = 0
    field_changes: dict[str, int] = field(default_factory=dict)
    samples: list[dict[str, Any]] = field(default_factory=list)
    dedupe: dict[str, Any] = field(default_factory=dict)
    finished: bool = False  # all records processed (not stopped by max_batches)
    next_cursor: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


def dto_from_job(job: Job) -> CollectedJob:
    """Rebuild the collector DTO from a stored row (published + stated values)."""
    return CollectedJob.model_construct(
        external_job_id=job.external_job_id, title=job.title, description_html=job.description,
        description_text=job.description_text, location=job.location, city=job.city, state=job.state,
        country=job.country, remote_type=job.remote_type, employment_type=job.employment_type,
        experience_min_years=job.experience_min_years, experience_max_years=job.experience_max_years,
        salary_min=job.salary_min, salary_max=job.salary_max, salary_currency=job.salary_currency,
        salary_period=job.salary_period, application_url=job.application_url, source_url=job.source_url,
        posted_at=job.posted_at, raw_data=None)


def derived_changes(job: Job, now: datetime) -> dict[str, tuple[Any, Any]]:
    values = job_values(normalize_job(dto_from_job(job), now=max(now, job.last_seen_at)))
    changes: dict[str, tuple[Any, Any]] = {}
    for name in DERIVED_FIELDS:
        new, old = values.get(name), getattr(job, name)
        if new is None and (name in _KEEP_IF_NONE or old is None):
            continue
        if new != old:
            changes[name] = (old, new)
    return changes


class JobMaintenanceService:
    def __init__(self, db: Database, settings: Settings) -> None:
        self.db = db
        self.settings = settings

    # ---------------------------------------------------------- normalize ---
    def normalize(self, *, mode: str = "report", batch_size: int | None = None,
                  max_batches: int | None = None, after: uuid.UUID | None = None) -> MaintenanceReport:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        size = batch_size or self.settings.dedupe.batch_size
        report = MaintenanceReport("normalize", mode)
        cursor = after
        now = datetime.now(timezone.utc)
        while max_batches is None or report.batches < max_batches:
            with self.db.session() as session:
                stmt = select(Job).order_by(Job.id).limit(size)
                if cursor is not None:
                    stmt = stmt.where(Job.id > cursor)
                jobs = session.scalars(stmt).all()
                if not jobs:
                    report.finished = True
                    session.rollback()
                    break
                report.batches += 1
                for job in jobs:
                    report.examined += 1
                    changes = derived_changes(job, now)
                    if not changes:
                        continue
                    report.changed += 1
                    for name in changes:
                        report.field_changes[name] = report.field_changes.get(name, 0) + 1
                    if len(report.samples) < 20:
                        report.samples.append({"job_id": str(job.id), "title": job.title, "changes": {
                            k: [json_safe(a), json_safe(b)] for k, (a, b) in changes.items()}})
                    if mode == "report":
                        continue
                    for name, (_, new) in changes.items():
                        setattr(job, name, new)
                    session.add(JobSourceHistory(
                        job_id=job.id, change_type=JobChangeType.NORMALIZED,
                        previous_values={k: json_safe(a) for k, (a, _) in changes.items()},
                        new_values={k: json_safe(b) for k, (_, b) in changes.items()},
                        content_hash=job.content_hash, discovered_at=now))
                cursor = jobs[-1].id
                if mode == "apply":
                    session.commit()
                else:
                    session.rollback()
                if len(jobs) < size:
                    report.finished = True
                    break
        report.next_cursor = None if report.finished else (str(cursor) if cursor else None)
        logger.info("normalize (%s): examined=%d changed=%d batches=%d", mode, report.examined,
                    report.changed, report.batches)
        return report

    # ------------------------------------------------------------- dedupe ---
    def dedupe(self, *, mode: str = "report", batch_size: int | None = None,
               max_batches: int | None = None, after: uuid.UUID | None = None) -> MaintenanceReport:
        """Batches are groups of companies (each company is compared as a whole)."""
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        size = batch_size or 50
        report = MaintenanceReport("dedupe", mode)
        total = DedupeStats()
        cursor = after
        while max_batches is None or report.batches < max_batches:
            with self.db.session() as session:
                stmt = (select(Job.company_id).where(Job.status != JobStatus.ARCHIVED)
                        .group_by(Job.company_id).having(func.count() > 1)
                        .order_by(Job.company_id).limit(size))
                if cursor is not None:
                    stmt = stmt.where(Job.company_id > cursor)
                companies = list(session.scalars(stmt))
                if not companies:
                    report.finished = True
                    session.rollback()
                    break
                report.batches += 1
                deduper = Deduplicator(session, self.settings.dedupe)
                for company_id in companies:
                    stats = deduper.dedupe_company(company_id)
                    total.merge(stats)
                    report.examined += stats.jobs_checked
                    report.changed += stats.linked + stats.candidates
                    for record in stats.created[: max(0, 20 - len(report.samples))]:
                        report.samples.append({"job_id": str(record.job_id),
                                               "duplicate_of": str(record.duplicate_of_job_id),
                                               "method": record.method.value, "status": record.status.value,
                                               "reason": record.reason})
                cursor = companies[-1]
                if mode == "apply":
                    session.commit()
                else:
                    session.rollback()  # report and dry_run write nothing
                if len(companies) < size:
                    report.finished = True
                    break
        report.dedupe = total.as_dict()
        report.next_cursor = None if report.finished else (str(cursor) if cursor else None)
        logger.info("dedupe (%s): %s", mode, report.dedupe)
        return report

    # ------------------------------------------------------------- status ---
    def status(self) -> dict[str, Any]:
        with self.db.session() as session:
            by_status = dict(session.execute(select(Job.status, func.count()).group_by(Job.status)).all())
            dup = dict(session.execute(select(JobDuplicate.status, func.count())
                                       .group_by(JobDuplicate.status)).all())
            missing = session.scalar(select(func.count()).where(Job.status == JobStatus.ACTIVE,
                                                                Job.missed_fetch_count > 0))
            unnormalized = session.scalar(select(func.count()).where(Job.canonical_url.is_(None)))
            linked = session.scalar(select(func.count()).where(Job.duplicate_of_job_id.is_not(None)))
        return {"jobs_by_status": {k.value: v for k, v in by_status.items()},
                "duplicates_by_status": {k.value: v for k, v in dup.items()},
                "jobs_linked_as_duplicate": linked, "active_jobs_with_misses": missing,
                "jobs_without_canonical_url": unnormalized,
                "lifecycle_rules": self.settings.lifecycle.model_dump()}
