"""Matching endpoints (M9): screening, Claude evaluation queue and results."""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from job_engine.api.dependencies import DbSessionDep
from job_engine.models import Job, JobMatchResult, JobMatchTask
from job_engine.models.enums import MatchRecommendation, MatchTaskStatus
from job_engine.services.candidate_profiles import ProfileNotFoundError
from job_engine.services.matching import (
    MatchingBusyError,
    MatchingService,
    result_to_dict,
    task_to_dict,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/matching", tags=["matching"])


def get_matching_service(request: Request) -> MatchingService:
    return request.app.state.matching


MatchingDep = Annotated[MatchingService, Depends(get_matching_service)]


class EvaluateRequest(BaseModel):
    max_batches: int | None = Field(default=None, ge=1, le=100)
    batch_size: int | None = Field(default=None, ge=1, le=25)
    wait: bool = False  # run synchronously (small runs / scripts); default: background


def _not_found(exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))


@router.post("/{profile_id}/screen")
def screen(profile_id: uuid.UUID, service: MatchingDep) -> dict[str, Any]:
    """Stage 1 (deterministic) for all active jobs. Fast; never calls Claude."""
    try:
        return service.screen(profile_id).as_dict()
    except ProfileNotFoundError as exc:
        raise _not_found(exc) from None


def _evaluate_in_background(service: MatchingService, profile_id: uuid.UUID, body: EvaluateRequest) -> None:
    try:
        report = service.evaluate(profile_id, max_batches=body.max_batches, batch_size=body.batch_size)
        logger.info("Matching evaluation for %s: %s", profile_id, report.as_dict())
    except Exception:
        logger.exception("Background matching evaluation for %s failed", profile_id)


@router.post("/{profile_id}/evaluate", status_code=status.HTTP_202_ACCEPTED)
def evaluate(profile_id: uuid.UUID, body: EvaluateRequest, service: MatchingDep,
             background: BackgroundTasks) -> dict[str, Any]:
    """Stage 2: send pending tasks to the Claude CLI in batches."""
    try:
        state = service.status(profile_id)
    except ProfileNotFoundError as exc:
        raise _not_found(exc) from None
    if body.wait:
        try:
            return service.evaluate(profile_id, max_batches=body.max_batches,
                                    batch_size=body.batch_size).as_dict()
        except MatchingBusyError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
        except ProfileNotFoundError as exc:
            raise _not_found(exc) from None
    if service.busy:
        raise HTTPException(status.HTTP_409_CONFLICT, "an evaluation run is already in progress")
    background.add_task(_evaluate_in_background, service, profile_id, body)
    return {"status": "started", "pending_due_now": state["pending_due_now"],
            "claude_available": state["claude"]["available"]}


@router.get("/{profile_id}/status")
def matching_status(profile_id: uuid.UUID, service: MatchingDep) -> dict[str, Any]:
    try:
        return {**service.status(profile_id), "evaluation_running": service.busy}
    except ProfileNotFoundError as exc:
        raise _not_found(exc) from None


@router.get("/{profile_id}/results")
def results(profile_id: uuid.UUID, session: DbSessionDep,
            min_score: Annotated[float, Query(ge=0, le=100)] = 0,
            recommendation: MatchRecommendation | None = None,
            limit: Annotated[int, Query(ge=1, le=500)] = 50,
            offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
    """Latest evaluation per job, best first (active jobs only)."""
    stmt = (select(JobMatchResult, Job).join(Job, Job.id == JobMatchResult.job_id)
            .options(joinedload(Job.company))
            .where(JobMatchResult.candidate_profile_id == profile_id, JobMatchResult.is_latest,
                   JobMatchResult.overall_score >= min_score, Job.status == "active")
            .order_by(JobMatchResult.overall_score.desc(), JobMatchResult.id).offset(offset).limit(limit))
    if recommendation is not None:
        stmt = stmt.where(JobMatchResult.recommendation == recommendation)
    return {"items": [result_to_dict(r, j) for r, j in session.execute(stmt).unique()]}


@router.get("/{profile_id}/tasks")
def tasks(profile_id: uuid.UUID, session: DbSessionDep,
          task_status: Annotated[MatchTaskStatus | None, Query(alias="status")] = None,
          limit: Annotated[int, Query(ge=1, le=500)] = 50,
          offset: Annotated[int, Query(ge=0)] = 0) -> dict[str, Any]:
    """Queue entries; ``status=excluded`` lists stage-1 exclusions with their reasons."""
    stmt = (select(JobMatchTask).options(joinedload(JobMatchTask.job).joinedload(Job.company))
            .where(JobMatchTask.candidate_profile_id == profile_id)
            .order_by(JobMatchTask.prescore.desc().nulls_last(), JobMatchTask.id)
            .offset(offset).limit(limit))
    if task_status is not None:
        stmt = stmt.where(JobMatchTask.status == task_status)
    return {"items": [task_to_dict(t, t.job) for t in session.scalars(stmt).unique()]}


@router.get("/{profile_id}/jobs/{job_id}")
def job_match(profile_id: uuid.UUID, job_id: uuid.UUID, session: DbSessionDep) -> dict[str, Any]:
    task = session.scalar(select(JobMatchTask).options(joinedload(JobMatchTask.job).joinedload(Job.company))
                          .where(JobMatchTask.candidate_profile_id == profile_id,
                                 JobMatchTask.job_id == job_id))
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This job has not been screened for the profile")
    history = session.scalars(select(JobMatchResult).where(
        JobMatchResult.candidate_profile_id == profile_id, JobMatchResult.job_id == job_id)
        .order_by(JobMatchResult.evaluated_at.desc()))
    return {"task": task_to_dict(task, task.job), "evaluations": [result_to_dict(r) for r in history]}


@router.post("/{profile_id}/retry-failed")
def retry_failed(profile_id: uuid.UUID, service: MatchingDep) -> dict[str, Any]:
    return {"requeued": service.retry_failed(profile_id)}


@router.post("/{profile_id}/rescore")
def rescore(profile_id: uuid.UUID, service: MatchingDep) -> dict[str, Any]:
    """Recompute overall scores of the latest results with the current weights (no Claude)."""
    return service.rescore(profile_id)
