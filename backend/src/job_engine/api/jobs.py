"""Job lifecycle, duplicate review and maintenance endpoints (M8)."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from job_engine.api.dependencies import DbSessionDep
from job_engine.models import Job, JobDuplicate, JobSourceHistory
from job_engine.models.enums import DuplicateStatus
from job_engine.services import dedupe
from job_engine.services.job_maintenance import JobMaintenanceService

router = APIRouter(prefix="/jobs", tags=["jobs"])


class ResolveRequest(BaseModel):
    action: Literal["confirm", "reject", "unlink"]
    note: str | None = Field(default=None, max_length=1000)


class MaintenanceRequest(BaseModel):
    mode: Literal["report", "dry_run", "apply"] = "report"
    batch_size: int | None = Field(default=None, ge=10, le=5000)
    max_batches: int = Field(default=10, ge=1, le=1000)
    after: uuid.UUID | None = None  # cursor from a previous call's next_cursor


def _maintenance(request: Request) -> JobMaintenanceService:
    return JobMaintenanceService(request.app.state.db, request.app.state.settings)


def _job_brief(job: Job) -> dict[str, Any]:
    return {"id": str(job.id), "title": job.title, "company_id": str(job.company_id),
            "location": job.location, "status": job.status.value, "source_url": job.source_url,
            "career_source_id": str(job.career_source_id) if job.career_source_id else None,
            "first_seen_at": job.first_seen_at, "last_seen_at": job.last_seen_at}


@router.get("/duplicates")
def list_duplicates(session: DbSessionDep, status_filter: Annotated[
        DuplicateStatus | None, Query(alias="status")] = DuplicateStatus.CANDIDATE,
        limit: Annotated[int, Query(ge=1, le=200)] = 50,
        offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
    dup, canon = aliased(Job), aliased(Job)
    stmt = (select(JobDuplicate, dup, canon).join(dup, JobDuplicate.job_id == dup.id)
            .join(canon, JobDuplicate.duplicate_of_job_id == canon.id))
    if status_filter is not None:
        stmt = stmt.where(JobDuplicate.status == status_filter)
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = session.execute(stmt.order_by(JobDuplicate.created_at.desc()).limit(limit).offset(offset)).all()
    return {"total": total, "items": [{
        "id": str(d.id), "method": d.method.value, "status": d.status.value,
        "score": float(d.score) if d.score is not None else None, "reason": d.reason,
        "reviewed_at": d.reviewed_at, "review_note": d.review_note,
        "job": _job_brief(j), "duplicate_of": _job_brief(c)} for d, j, c in rows]}


@router.post("/duplicates/{duplicate_id}/resolve")
def resolve_duplicate(duplicate_id: uuid.UUID, body: ResolveRequest, session: DbSessionDep) -> dict[str, Any]:
    record = session.get(JobDuplicate, duplicate_id)
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Duplicate record not found")
    try:
        dedupe.resolve(session, record, body.action, body.note)
    except ValueError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    session.commit()
    return {"id": str(record.id), "status": record.status.value, "reviewed_at": record.reviewed_at}


@router.get("/maintenance/status")
def maintenance_status(request: Request) -> dict[str, Any]:
    return _maintenance(request).status()


@router.post("/maintenance/{operation}")
def run_maintenance(operation: Literal["normalize", "dedupe"], body: MaintenanceRequest,
                    request: Request) -> dict[str, Any]:
    """Bounded batches; repeat with ``after = next_cursor`` until ``finished``."""
    service = _maintenance(request)
    runner = service.normalize if operation == "normalize" else service.dedupe
    return runner(mode=body.mode, batch_size=body.batch_size, max_batches=body.max_batches,
                  after=body.after).as_dict()


@router.get("/{job_id}/history")
def job_history(job_id: uuid.UUID, session: DbSessionDep) -> dict[str, Any]:
    job = session.get(Job, job_id)
    if job is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    entries = session.scalars(select(JobSourceHistory).where(JobSourceHistory.job_id == job_id)
                              .order_by(JobSourceHistory.discovered_at, JobSourceHistory.id))
    return {"job": {**_job_brief(job), "missed_fetch_count": job.missed_fetch_count,
                    "closed_at": job.closed_at,
                    "duplicate_of_job_id": str(job.duplicate_of_job_id) if job.duplicate_of_job_id else None},
            "history": [{"change_type": h.change_type.value, "discovered_at": h.discovered_at,
                         "previous_values": h.previous_values, "new_values": h.new_values,
                         "discovery_run_id": str(h.discovery_run_id) if h.discovery_run_id else None}
                        for h in entries]}
