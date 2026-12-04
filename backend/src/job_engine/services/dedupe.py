"""Layered, conservative duplicate detection (M8).

Precedence (strongest first); jobs of *different companies* are never related:

1. **Source + external ID** — handled by ``ingest_jobs`` (unique per source).
   Within one source, a posting whose canonical URL matches a row without a
   conflicting external ID is the same row (updated, not duplicated).
2. **Canonical URL** — another source of the same company lists a posting whose
   canonical source/application URL equals this one's -> ``linked``. URLs shared
   by several postings of one source (e.g. a generic "/apply" link or a listing
   page) are ignored.
3. **Content hash** — identical normalized title + description + location +
   type at the same company -> ``linked``. Without a description the hash is weak,
   so it only yields a ``candidate``.
4. **Title + location** / **similar title** — same company, same normalized
   title and location, or token similarity >= threshold with compatible
   locations -> ``candidate`` for manual review only. Titles alone never merge.

Nothing is merged or deleted: the later job points at the earliest one through
``duplicate_of_job_id``, every relation is recorded in ``job_duplicates`` (method,
score, reason) and in the job's history. Rejected pairs are never suggested again.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from job_engine.config.settings import DedupeConfig
from job_engine.models.enums import DuplicateMethod, DuplicateStatus, JobChangeType, JobStatus, RemoteType
from job_engine.models.job import Job, JobDuplicate
from job_engine.models.job_history import JobSourceHistory
from job_engine.utils.urls import canonical_url

logger = logging.getLogger(__name__)

STRONG = (DuplicateMethod.CANONICAL_URL, DuplicateMethod.CONTENT_HASH)


@dataclass
class DedupeStats:
    jobs_checked: int = 0
    linked: int = 0
    candidates: int = 0
    by_method: Counter = field(default_factory=Counter)
    created: list[JobDuplicate] = field(default_factory=list)  # new pair records (for reports)

    def as_dict(self) -> dict[str, Any]:
        return {"jobs_checked": self.jobs_checked, "linked": self.linked,
                "candidates": self.candidates, "by_method": dict(self.by_method)}

    def merge(self, other: DedupeStats) -> None:
        self.jobs_checked += other.jobs_checked
        self.linked += other.linked
        self.candidates += other.candidates
        self.by_method.update(other.by_method)
        self.created.extend(other.created)


# ----------------------------------------------------------------- keys ---
def location_key(job: Job) -> str | None:
    """Comparable location: city+country when known, else the published text."""
    if job.city or job.country:
        return f"{(job.city or '').casefold()}|{(job.country or '').casefold()}"
    if job.location:
        return " ".join(job.location.casefold().replace(",", " ").split())
    if job.remote_type == RemoteType.REMOTE:
        return "remote"
    return None


def locations_compatible(a: Job, b: Job) -> bool:
    ka, kb = location_key(a), location_key(b)
    if ka is None or kb is None:
        return False  # unknown location: never assume they are the same place
    return ka == kb


def title_similarity(a: str, b: str) -> float:
    """Jaccard similarity of normalized-title tokens."""
    ta, tb = set(a.split()), set(b.split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def url_keys(job: Job) -> set[str]:
    keys = {job.canonical_url} if job.canonical_url else set()
    if job.application_url and (app := canonical_url(job.application_url)):
        keys.add(app)
    return keys


def _older_first(a: Job, b: Job) -> tuple[Job, Job]:
    """(canonical, duplicate): the earliest-seen job is the canonical one."""
    return (a, b) if (a.first_seen_at, str(a.id)) <= (b.first_seen_at, str(b.id)) else (b, a)


def _root(job: Job, by_id: dict[uuid.UUID, Job]) -> Job:
    seen = set()
    while job.duplicate_of_job_id and job.duplicate_of_job_id in by_id and job.id not in seen:
        seen.add(job.id)
        job = by_id[job.duplicate_of_job_id]
    return job


# --------------------------------------------------------------- engine ---
class Deduplicator:
    def __init__(self, session: Session, config: DedupeConfig, *, run_id: uuid.UUID | None = None) -> None:
        self.session = session
        self.config = config
        self.run_id = run_id

    def dedupe_company(self, company_id: uuid.UUID, job_ids: set[uuid.UUID] | None = None) -> DedupeStats:
        """Check ``job_ids`` (default: every job) of one company against all its other jobs."""
        stats = DedupeStats()
        jobs = self.session.scalars(select(Job).where(
            Job.company_id == company_id, Job.status != JobStatus.ARCHIVED)).all()
        if len(jobs) < 2:
            stats.jobs_checked = len(jobs) if job_ids is None else len(job_ids & {j.id for j in jobs})
            return stats
        by_id = {j.id: j for j in jobs}
        ids = [j.id for j in jobs]
        known: dict[frozenset[uuid.UUID], JobDuplicate] = {
            frozenset((d.job_id, d.duplicate_of_job_id)): d
            for d in self.session.scalars(select(JobDuplicate).where(
                or_(JobDuplicate.job_id.in_(ids), JobDuplicate.duplicate_of_job_id.in_(ids))))
        }
        # URL keys shared by several postings of one source are not identities.
        per_source: Counter = Counter()
        for job in jobs:
            for key in url_keys(job):
                per_source[(job.career_source_id, key)] += 1
        unique_keys = {j.id: {k for k in url_keys(j) if per_source[(j.career_source_id, k)] == 1} for j in jobs}

        targets = [j for j in jobs if job_ids is None or j.id in job_ids]
        targets.sort(key=lambda j: (j.first_seen_at, str(j.id)))
        for job in targets:
            stats.jobs_checked += 1
            found = 0
            for other in jobs:
                if other.id == job.id or found >= self.config.max_candidates_per_job:
                    continue
                pair = frozenset((job.id, other.id))
                if pair in known:
                    continue
                if _root(job, by_id).id == _root(other, by_id).id:
                    continue  # already in the same duplicate group
                verdict = self._compare(job, other, unique_keys)
                if verdict is None:
                    continue
                method, status, score, reason = verdict
                canonical, duplicate = _older_first(job, other)
                record = self._record(duplicate, canonical, method, status, score, reason, by_id)
                known[pair] = record
                stats.created.append(record)
                found += 1
                stats.by_method[method.value] += 1
                if status == DuplicateStatus.LINKED:
                    stats.linked += 1
                else:
                    stats.candidates += 1
        self.session.flush()
        return stats

    def _compare(self, job: Job, other: Job, unique_keys: dict[uuid.UUID, set[str]]):
        shared = unique_keys[job.id] & unique_keys[other.id]
        if shared and job.career_source_id != other.career_source_id:
            return (DuplicateMethod.CANONICAL_URL, DuplicateStatus.LINKED, Decimal("1"),
                    {"rule": "same canonical source/application URL", "url": sorted(shared)[0]})
        if job.content_hash and job.content_hash == other.content_hash:
            if job.description_text and other.description_text:
                return (DuplicateMethod.CONTENT_HASH, DuplicateStatus.LINKED, Decimal("1"),
                        {"rule": "identical title, description, location and type",
                         "content_hash": job.content_hash})
            return (DuplicateMethod.CONTENT_HASH, DuplicateStatus.CANDIDATE, Decimal("0.9"),
                    {"rule": "identical title/location/type but no description to compare"})
        if job.normalized_title == other.normalized_title and locations_compatible(job, other):
            return (DuplicateMethod.TITLE_LOCATION, DuplicateStatus.CANDIDATE, Decimal("0.85"),
                    {"rule": "same normalized title and location, different content",
                     "title": job.normalized_title, "location": location_key(job)})
        score = title_similarity(job.normalized_title, other.normalized_title)
        if score >= self.config.similarity_threshold and locations_compatible(job, other):
            return (DuplicateMethod.SIMILAR_TITLE, DuplicateStatus.CANDIDATE, Decimal(str(round(score, 3))),
                    {"rule": "similar title, same location", "titles": [job.normalized_title,
                                                                      other.normalized_title]})
        return None

    def _record(self, duplicate: Job, canonical: Job, method: DuplicateMethod, status: DuplicateStatus,
                score: Decimal, reason: dict[str, Any], by_id: dict[uuid.UUID, Job]) -> JobDuplicate:
        record = JobDuplicate(id=uuid.uuid4(), job_id=duplicate.id, duplicate_of_job_id=canonical.id,
                              method=method, status=status, score=score, reason=reason)
        self.session.add(record)
        if status == DuplicateStatus.LINKED:
            link(self.session, duplicate, _root(canonical, by_id), method, reason, run_id=self.run_id,
                 by_id=by_id)
        return record


def link(session: Session, duplicate: Job, canonical: Job, method: DuplicateMethod,
         reason: dict[str, Any], *, run_id: uuid.UUID | None = None,
         by_id: dict[uuid.UUID, Job] | None = None) -> None:
    """Point ``duplicate`` (and anything already pointing at it) at ``canonical``."""
    now = datetime.now(timezone.utc)
    previous = duplicate.duplicate_of_job_id
    duplicate.duplicate_of_job_id = canonical.id
    session.add(JobSourceHistory(
        job_id=duplicate.id, discovery_run_id=run_id, change_type=JobChangeType.DUPLICATE_LINKED,
        previous_values={"duplicate_of_job_id": str(previous) if previous else None},
        new_values={"duplicate_of_job_id": str(canonical.id), "method": method.value, **reason},
        content_hash=duplicate.content_hash, discovered_at=now))
    children = (j for j in (by_id or {}).values() if j.duplicate_of_job_id == duplicate.id) if by_id else \
        session.scalars(select(Job).where(Job.duplicate_of_job_id == duplicate.id))
    for child in list(children):
        child.duplicate_of_job_id = canonical.id
        session.add(JobSourceHistory(
            job_id=child.id, discovery_run_id=run_id, change_type=JobChangeType.DUPLICATE_LINKED,
            previous_values={"duplicate_of_job_id": str(duplicate.id)},
            new_values={"duplicate_of_job_id": str(canonical.id), "rule": "group re-rooted"},
            content_hash=child.content_hash, discovered_at=now))


def resolve(session: Session, record: JobDuplicate, action: str, note: str | None = None) -> JobDuplicate:
    """Manual review: ``confirm`` a candidate (links it), ``reject`` a candidate or
    ``unlink`` an automatic link (both mark the pair as different jobs)."""
    now = datetime.now(timezone.utc)
    duplicate = session.get(Job, record.job_id)
    canonical = session.get(Job, record.duplicate_of_job_id)
    if action == "confirm":
        if record.status not in (DuplicateStatus.CANDIDATE, DuplicateStatus.REJECTED):
            raise ValueError(f"cannot confirm a {record.status.value} pair")
        record.status = DuplicateStatus.CONFIRMED
        target = canonical
        while target.duplicate_of_job_id is not None:  # link to the group's root
            target = session.get(Job, target.duplicate_of_job_id)
        if target.id != duplicate.id:
            link(session, duplicate, target, record.method, {"rule": "confirmed by review", "note": note})
    elif action in ("reject", "unlink"):
        if action == "reject" and record.status != DuplicateStatus.CANDIDATE:
            raise ValueError(f"cannot reject a {record.status.value} pair (use unlink)")
        if action == "unlink" and record.status not in (DuplicateStatus.LINKED, DuplicateStatus.CONFIRMED):
            raise ValueError(f"cannot unlink a {record.status.value} pair")
        if action == "unlink" and duplicate.duplicate_of_job_id is not None:
            session.add(JobSourceHistory(
                job_id=duplicate.id, change_type=JobChangeType.DUPLICATE_UNLINKED,
                previous_values={"duplicate_of_job_id": str(duplicate.duplicate_of_job_id)},
                new_values={"duplicate_of_job_id": None, "note": note},
                content_hash=duplicate.content_hash, discovered_at=now))
            duplicate.duplicate_of_job_id = None
        record.status = DuplicateStatus.REJECTED
    else:
        raise ValueError(f"unknown action '{action}'")
    record.reviewed_at = now
    record.review_note = note
    session.flush()
    return record
