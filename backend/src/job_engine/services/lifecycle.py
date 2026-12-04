"""Job lifecycle after each source observation (M8).

A job is marked ``expired`` only when **all** of these hold:

* the source was fetched successfully and *completely* (no failed/blocked fetch,
  no skipped postings, no page/size cap reached) — the caller decides;
* the fetch does not look broken: it returned at least one job, and it did not
  drop more than ``max_missing_fraction`` of the source's active jobs at once;
* the job was absent from ``closure_min_missed_fetches`` such fetches in a row;
* it was last seen more than ``closure_grace_days`` ago.

Seen jobs get ``missed_fetch_count = 0`` in ``ingest_jobs``. Expired jobs keep
their history and are re-opened (with history) when a source lists them again.
Jobs are never deleted and never closed because a fetch failed.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from job_engine.config.settings import LifecycleConfig
from job_engine.models.company import CompanyCareerSource
from job_engine.models.enums import JobChangeType, JobStatus
from job_engine.models.job import Job
from job_engine.models.job_history import JobSourceHistory

logger = logging.getLogger(__name__)


@dataclass
class LifecycleStats:
    counted: bool = False
    skipped_reason: str | None = None
    active_before: int = 0
    missing: int = 0
    expired: int = 0
    expired_ids: list[uuid.UUID] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {"counted": self.counted, "skipped_reason": self.skipped_reason,
                "active_before": self.active_before, "missing": self.missing, "expired": self.expired}


def record_observation(session: Session, source: CompanyCareerSource, seen_job_ids: set[uuid.UUID],
                       observed_at: datetime, config: LifecycleConfig, *, complete: bool,
                       run_id: uuid.UUID | None = None) -> LifecycleStats:
    """Count absences of the source's active jobs after a successful fetch."""
    stats = LifecycleStats()
    active = session.scalars(select(Job).where(Job.career_source_id == source.id,
                                               Job.status == JobStatus.ACTIVE)).all()
    stats.active_before = len(active)
    missing = [j for j in active if j.id not in seen_job_ids]
    stats.missing = len(missing)
    if not complete:
        stats.skipped_reason = "incomplete fetch"
        return stats
    if not missing:
        stats.counted = True
        return stats
    if not seen_job_ids:
        stats.skipped_reason = "fetch returned no jobs"
        return stats
    if (len(active) >= config.min_active_for_fraction_guard
            and len(missing) / len(active) > config.max_missing_fraction):
        stats.skipped_reason = (f"suspicious drop: {len(missing)} of {len(active)} active jobs missing "
                                f"(> {config.max_missing_fraction:.0%})")
        logger.warning("Source %s: %s; absences not counted", source.id, stats.skipped_reason)
        return stats

    stats.counted = True
    cutoff = observed_at - timedelta(days=config.closure_grace_days)
    for job in missing:
        job.missed_fetch_count += 1
        if job.missed_fetch_count >= config.closure_min_missed_fetches and job.last_seen_at <= cutoff:
            job.status = JobStatus.EXPIRED
            job.closed_at = observed_at
            session.add(JobSourceHistory(
                job_id=job.id, discovery_run_id=run_id, change_type=JobChangeType.EXPIRED,
                previous_values={"status": JobStatus.ACTIVE.value},
                new_values={"status": JobStatus.EXPIRED.value,
                            "reason": "absent from consecutive complete fetches",
                            "missed_fetch_count": job.missed_fetch_count,
                            "last_seen_at": job.last_seen_at.isoformat(),
                            "grace_days": config.closure_grace_days},
                content_hash=job.content_hash, discovered_at=observed_at))
            stats.expired += 1
            stats.expired_ids.append(job.id)
    session.flush()
    return stats
