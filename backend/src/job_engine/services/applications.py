"""Manually tracked job applications (M10 dashboard).

Tracking only: the engine never submits an application anywhere. Rows are never
deleted; withdrawing is a status. A status past "saved" requires the date the
user applied (the database enforces it too); it is never assumed.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select, true
from sqlalchemy.orm import Session

from job_engine.models import Company, Job, JobApplication
from job_engine.models.enums import ApplicationStatus
from job_engine.services.dashboard import active_profile_id, application_dict

NEEDS_DATE = frozenset(ApplicationStatus) - {ApplicationStatus.SAVED, ApplicationStatus.WITHDRAWN}


class ApplicationError(ValueError):
    pass


class ApplicationConflictError(ApplicationError):
    pass


class ApplicationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: uuid.UUID
    candidate_profile_id: uuid.UUID | None = None
    status: ApplicationStatus = ApplicationStatus.SAVED
    applied_at: datetime | None = None
    resume_version: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=5000)
    follow_up_at: datetime | None = None

    @model_validator(mode="after")
    def _date(self) -> ApplicationCreate:
        if self.status in NEEDS_DATE and self.applied_at is None:
            raise ValueError(f"applied_at is required for status '{self.status.value}'")
        return self


class ApplicationUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ApplicationStatus | None = None
    applied_at: datetime | None = None
    resume_version: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=5000)
    follow_up_at: datetime | None = None


def create_application(session: Session, data: ApplicationCreate) -> JobApplication:
    pid = active_profile_id(session, data.candidate_profile_id)
    if pid is None:
        raise ApplicationError("no candidate profile: create one first or pass candidate_profile_id")
    if session.get(Job, data.job_id) is None:
        raise ApplicationError("job not found")
    exists = session.scalar(select(JobApplication.id).where(
        JobApplication.job_id == data.job_id, JobApplication.candidate_profile_id == pid))
    if exists:
        raise ApplicationConflictError("this job is already tracked for the profile")
    app = JobApplication(candidate_profile_id=pid, job_id=data.job_id, application_status=data.status,
                         applied_at=data.applied_at, resume_version=data.resume_version,
                         notes=data.notes, follow_up_at=data.follow_up_at)
    session.add(app)
    session.flush()
    return app


def update_application(session: Session, app: JobApplication, patch: dict[str, Any]) -> JobApplication:
    status = patch.get("status", app.application_status)
    applied = patch["applied_at"] if "applied_at" in patch else app.applied_at
    if status in NEEDS_DATE and applied is None:
        raise ApplicationError(f"applied_at is required for status '{status.value}'")
    for key, value in patch.items():
        setattr(app, "application_status" if key == "status" else key, value)
    session.flush()
    return app


def list_applications(session: Session, *, status: ApplicationStatus | None = None,
                      profile_id: uuid.UUID | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    pid = active_profile_id(session, profile_id)
    stmt = (select(JobApplication, Job, Company.name).join(Job, Job.id == JobApplication.job_id)
            .join(Company, Company.id == Job.company_id))
    if pid:
        stmt = stmt.where(JobApplication.candidate_profile_id == pid)
    if status is not None:
        stmt = stmt.where(JobApplication.application_status == status)
    total = session.scalar(select(func.count()).select_from(
        stmt.with_only_columns(JobApplication.id).subquery())) or 0
    rows = session.execute(stmt.order_by(JobApplication.updated_at.desc(), JobApplication.id)
                           .limit(limit).offset(offset)).all()
    counts = dict(session.execute(
        select(JobApplication.application_status, func.count())
        .where(JobApplication.candidate_profile_id == pid if pid else true())
        .group_by(JobApplication.application_status)).all())
    return {"total": total, "limit": limit, "offset": offset,
            "counts": {s.value: counts.get(s, 0) for s in ApplicationStatus},
            "items": [application_dict(a, j, c) for a, j, c in rows]}
