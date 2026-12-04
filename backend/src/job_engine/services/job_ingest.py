"""Central job upsert pipeline used by every collector.

Every DTO is first normalized by ``job_normalizer.normalize_job`` (M8), so all
collectors share the same rules.

Identity within a source (matches the DB unique indexes):
  1. ``(career_source_id, external_job_id)`` when the source provides an ID
  2. ``(career_source_id, source_url)`` otherwise
  3. fallback: same canonical URL in the same source when the external IDs do not
     conflict (e.g. a tracking parameter changed, or an ID appeared later)
Cross-source duplicates are handled afterwards by ``services/dedupe.py``.

Update rules:
  - known values are never overwritten with ``None``
  - ``last_seen_at`` moves forward on every observation
  - meaningful field changes are written to ``job_source_history``
    (descriptions are tracked through ``content_hash``, not copied into history)
  - an expired/closed job that is observed again is re-opened (with history);
    archived jobs stay archived (a local decision)
  - nothing is ever closed here: absence from one fetch proves nothing
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from job_engine.models.company import CompanyCareerSource
from job_engine.models.enums import JobChangeType, JobStatus, RemoteType
from job_engine.models.job import Job
from job_engine.models.job_history import JobSourceHistory
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.job_normalizer import normalize_job
from job_engine.services.normalization import content_hash, normalize_title
from job_engine.utils.urls import canonical_url

logger = logging.getLogger(__name__)

#: Fields compared for change detection and recorded in history.
TRACKED_FIELDS: tuple[str, ...] = (
    "title",
    "normalized_title",
    "location",
    "city",
    "state",
    "country",
    "remote_type",
    "employment_type",
    "experience_min_years",
    "experience_max_years",
    "salary_min",
    "salary_max",
    "salary_currency",
    "salary_period",
    "application_url",
    "source_url",
    "posted_at",
)
FLUSH_EVERY = 200


@dataclass
class IngestStats:
    received: int = 0
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    reopened: int = 0
    duplicates_in_payload: int = 0
    matched_by_canonical_url: int = 0
    job_ids: list[uuid.UUID] = field(default_factory=list)
    changed_ids: list[uuid.UUID] = field(default_factory=list)  # inserted/updated/reopened

    def as_dict(self) -> dict[str, int]:
        return {k: v for k, v in self.__dict__.items() if isinstance(v, int)}


def json_safe(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    return value


def job_values(dto: CollectedJob) -> dict[str, Any]:
    """Column values for a job built from a DTO (``None`` = not provided)."""
    values: dict[str, Any] = {
        "external_job_id": dto.external_job_id,
        "title": dto.title,
        "normalized_title": normalize_title(dto.title),
        "description": dto.description_html,
        "description_text": dto.description_text,
        "location": dto.location,
        "city": dto.city,
        "state": dto.state,
        "country": dto.country,
        "remote_type": dto.remote_type,
        "employment_type": dto.employment_type,
        "experience_min_years": dto.experience_min_years,
        "experience_max_years": dto.experience_max_years,
        "salary_min": dto.salary_min,
        "salary_max": dto.salary_max,
        "salary_currency": dto.salary_currency,
        "salary_period": dto.salary_period,
        "application_url": dto.application_url,
        "source_url": dto.source_url,
        "posted_at": dto.posted_at,
        "raw_data": dto.raw_data,
        "canonical_url": canonical_url(dto.source_url),
    }
    if values["raw_data"] is None:
        del values["raw_data"]  # leave the column SQL NULL (JSONB would store JSON 'null')
    values["content_hash"] = content_hash(
        title=dto.title,
        description_text=dto.description_text,
        location=dto.location,
        employment_type=json_safe(dto.employment_type),
        remote_type=json_safe(dto.remote_type),
    )
    return values


def hash_for_job(job: Job) -> str:
    return content_hash(
        title=job.title,
        description_text=job.description_text,
        location=job.location,
        employment_type=json_safe(job.employment_type),
        remote_type=json_safe(job.remote_type),
    )


def _key(dto: CollectedJob) -> tuple[str, str]:
    return ("ext", dto.external_job_id) if dto.external_job_id else ("url", dto.source_url)


def ingest_jobs(
    session: Session,
    source: CompanyCareerSource,
    jobs: list[CollectedJob],
    *,
    seen_at: datetime,
    discovery_run_id: uuid.UUID | None = None,
) -> IngestStats:
    """Upsert ``jobs`` observed at ``source``. Caller owns the transaction."""
    stats = IngestStats(received=len(jobs))
    existing = session.scalars(select(Job).where(Job.career_source_id == source.id)).all()
    index: dict[tuple[str, str], Job] = {}
    by_canonical: dict[str, list[Job]] = {}
    for job in existing:
        index[("ext", job.external_job_id) if job.external_job_id else ("url", job.source_url)] = job
        if job.canonical_url:
            by_canonical.setdefault(job.canonical_url, []).append(job)

    seen: set[tuple[str, str]] = set()
    claimed: set[uuid.UUID] = set()
    for position, raw_dto in enumerate(jobs, start=1):
        dto = normalize_job(raw_dto, now=seen_at)
        key = _key(dto)
        if key in seen:
            stats.duplicates_in_payload += 1
            continue
        seen.add(key)
        values = job_values(dto)
        job = index.get(key)
        if job is None:
            job = _canonical_match(by_canonical.get(values["canonical_url"] or "", []), dto, claimed)
            if job is not None:
                stats.matched_by_canonical_url += 1
                if dto.external_job_id is None:
                    values["external_job_id"] = job.external_job_id  # keep the known ID
        if job is not None and job.id in claimed:
            stats.duplicates_in_payload += 1
            continue
        if job is None:
            job = _insert(session, source, values, seen_at, discovery_run_id)
            index[key] = job
            if values["canonical_url"]:
                by_canonical.setdefault(values["canonical_url"], []).append(job)
            stats.inserted += 1
            stats.changed_ids.append(job.id)
        else:
            outcome = _update(session, job, values, seen_at, discovery_run_id)
            if outcome == "reopened":
                stats.reopened += 1
                stats.updated += 1
            elif outcome == "updated":
                stats.updated += 1
            else:
                stats.unchanged += 1
            if outcome != "unchanged":
                stats.changed_ids.append(job.id)
        claimed.add(job.id)
        stats.job_ids.append(job.id)
        if position % FLUSH_EVERY == 0:
            session.flush()
    session.flush()
    return stats


def _canonical_match(candidates: list[Job], dto: CollectedJob, claimed: set[uuid.UUID]) -> Job | None:
    """The single same-source job with this canonical URL whose external ID does not
    conflict; ``None`` when absent or ambiguous (several postings share the URL)."""
    usable = [j for j in candidates if j.id not in claimed and (
        j.external_job_id is None or dto.external_job_id is None or j.external_job_id == dto.external_job_id)]
    return usable[0] if len(usable) == 1 and len(candidates) == 1 else None


def _insert(session: Session, source: CompanyCareerSource, values: dict[str, Any],
            seen_at: datetime, run_id: uuid.UUID | None) -> Job:
    job = Job(
        id=uuid.uuid4(),
        company_id=source.company_id,
        career_source_id=source.id,
        first_seen_at=seen_at,
        last_seen_at=seen_at,
        status=JobStatus.ACTIVE,
        **values,
    )
    session.add(job)
    session.add(
        JobSourceHistory(
            job_id=job.id,
            discovery_run_id=run_id,
            change_type=JobChangeType.CREATED,
            new_values={f: json_safe(values.get(f)) for f in TRACKED_FIELDS
                        if values.get(f) is not None},
            content_hash=values["content_hash"],
            discovered_at=seen_at,
        )
    )
    return job


def _update(session: Session, job: Job, values: dict[str, Any], seen_at: datetime,
            run_id: uuid.UUID | None) -> str:
    previous: dict[str, Any] = {}
    new: dict[str, Any] = {}
    for name in TRACKED_FIELDS:
        incoming = values.get(name)
        if incoming is None or incoming == RemoteType.UNKNOWN:
            continue  # never erase known data with "not provided"
        current = getattr(job, name)
        if current != incoming:
            previous[name] = json_safe(current)
            new[name] = json_safe(incoming)
            setattr(job, name, incoming)

    if values["description_text"] is not None and values["description_text"] != job.description_text:
        job.description = values["description"]
        job.description_text = values["description_text"]
    elif values["description"] is not None and job.description is None:
        job.description = values["description"]
    # Hash of the merged state, so an omitted description never looks like a change.
    merged_hash = hash_for_job(job)
    if merged_hash != job.content_hash:
        previous["content_hash"] = job.content_hash
        new["content_hash"] = merged_hash
        job.content_hash = merged_hash
    if values.get("raw_data") is not None:
        job.raw_data = values["raw_data"]
    if values["canonical_url"]:
        job.canonical_url = values["canonical_url"]
    if values["external_job_id"] and job.external_job_id is None:
        previous["external_job_id"], new["external_job_id"] = None, values["external_job_id"]
        job.external_job_id = values["external_job_id"]
    job.missed_fetch_count = 0  # seen again
    if seen_at > job.last_seen_at:
        job.last_seen_at = seen_at

    reopened = job.status in (JobStatus.EXPIRED, JobStatus.CLOSED)
    if reopened:
        previous["status"], new["status"] = job.status.value, JobStatus.ACTIVE.value
        job.status = JobStatus.ACTIVE
        job.closed_at = None

    if not previous:
        return "unchanged"
    session.add(
        JobSourceHistory(
            job_id=job.id,
            discovery_run_id=run_id,
            change_type=JobChangeType.REOPENED if reopened else JobChangeType.UPDATED,
            previous_values=previous,
            new_values=new,
            content_hash=job.content_hash,
            discovered_at=seen_at,
        )
    )
    return "reopened" if reopened else "updated"
