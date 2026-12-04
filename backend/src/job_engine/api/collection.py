"""Job collection endpoints (ATS boards)."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select

from job_engine.api.dependencies import DbSessionDep, SettingsDep
from job_engine.ats import provider_support, supported_providers
from job_engine.models.job_history import JobDiscoveryRun
from job_engine.services.collection import (
    COLLECTION_RUN_TYPES,
    CollectionService,
    RunAlreadyActiveError,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/collection", tags=["collection"])


def get_collection_service(request: Request) -> CollectionService:
    return request.app.state.collection


CollectionDep = Annotated[CollectionService, Depends(get_collection_service)]


class CollectionRequest(BaseModel):
    source_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    provider: str | None = Field(default=None, max_length=50)
    dry_run: bool = False


class RunSummary(BaseModel):
    id: uuid.UUID
    run_type: str
    status: str
    started_at: datetime
    completed_at: datetime | None
    sources_processed: int
    jobs_discovered: int
    jobs_inserted: int
    jobs_updated: int
    jobs_failed: int
    error_summary: str | None
    metadata: dict[str, Any]


def _summary(run: JobDiscoveryRun) -> RunSummary:
    return RunSummary(
        id=run.id, run_type=run.run_type.value, status=run.status.value,
        started_at=run.started_at, completed_at=run.completed_at,
        sources_processed=run.sources_processed, jobs_discovered=run.jobs_discovered,
        jobs_inserted=run.jobs_inserted, jobs_updated=run.jobs_updated,
        jobs_failed=run.jobs_failed, error_summary=run.error_summary,
        metadata=run.run_metadata,
    )


def _execute_in_background(service: CollectionService, run_id: uuid.UUID,
                           source_ids: list[uuid.UUID] | None, provider: str | None) -> None:
    try:
        service.execute_run(run_id, source_ids=source_ids, provider=provider)
    except Exception:  # already recorded on the run; keep the server alive
        logger.exception("Background collection run %s failed", run_id)


@router.get("/providers")
def list_supported_providers() -> dict[str, object]:
    """Collectable providers plus every adapter's support level."""
    return {"providers": supported_providers(), "support": provider_support()}


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
def start_collection(body: CollectionRequest, background: BackgroundTasks,
                     service: CollectionDep, settings: SettingsDep) -> dict[str, Any]:
    if body.provider and body.provider not in supported_providers():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            f"Unsupported provider '{body.provider}'")
    if body.dry_run:
        # Synchronous preview, bounded so the request stays short.
        report = service.dry_run(source_ids=body.source_ids, provider=body.provider,
                                 limit=settings.collection.max_dry_run_sources)
        return report.as_dict()
    try:
        run_id = service.start_run(source_ids=body.source_ids, provider=body.provider)
    except RunAlreadyActiveError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    background.add_task(_execute_in_background, service, run_id, body.source_ids, body.provider)
    return {"run_id": str(run_id), "status": "running"}


@router.get("/runs", response_model=list[RunSummary])
def list_runs(session: DbSessionDep,
              limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[RunSummary]:
    runs = session.scalars(
        select(JobDiscoveryRun)
        .where(JobDiscoveryRun.run_type.in_(COLLECTION_RUN_TYPES))  # company runs: /discovery/runs
        .order_by(JobDiscoveryRun.started_at.desc()).limit(limit)
    ).all()
    return [_summary(r) for r in runs]


@router.get("/runs/{run_id}", response_model=RunSummary)
def get_run(run_id: uuid.UUID, session: DbSessionDep) -> RunSummary:
    run = session.get(JobDiscoveryRun, run_id)
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Run not found")
    return _summary(run)
