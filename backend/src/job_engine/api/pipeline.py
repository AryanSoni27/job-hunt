"""Daily pipeline status (M12). Runs are started by scripts/run_pipeline.py
(Task Scheduler or by hand), not by the API: a run can take a long time."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from job_engine.api.dependencies import DatabaseDep, DbSessionDep, SettingsDep
from job_engine.models import PipelineRun
from job_engine.pipeline.runner import lock_held, run_dict

router = APIRouter(prefix="/pipeline", tags=["pipeline"])


@router.get("/runs")
def list_runs(session: DbSessionDep, limit: Annotated[int, Query(ge=1, le=100)] = 10) -> list[dict[str, Any]]:
    runs = session.scalars(select(PipelineRun).options(selectinload(PipelineRun.stages))
                           .order_by(PipelineRun.started_at.desc()).limit(limit)).all()
    return [run_dict(r) for r in runs]


@router.get("/runs/{run_id}")
def get_run(run_id: uuid.UUID, session: DbSessionDep) -> dict[str, Any]:
    run = session.scalars(select(PipelineRun).options(selectinload(PipelineRun.stages))
                          .where(PipelineRun.id == run_id)).first()
    if run is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pipeline run not found")
    return run_dict(run)


@router.get("/status")
def pipeline_status(db: DatabaseDep, settings: SettingsDep) -> dict[str, Any]:
    cfg = settings.pipeline
    return {"running": lock_held(db), "schedule_time": cfg.schedule_time, "timezone": cfg.timezone,
            "stages": cfg.stages.model_dump(),
            "command": "python scripts/run_pipeline.py --scheduled --log-file auto"}
