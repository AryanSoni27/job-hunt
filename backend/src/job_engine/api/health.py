"""Health-check endpoints."""

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, status
from fastapi.responses import JSONResponse

from job_engine.api.dependencies import DatabaseDep, SettingsDep
from job_engine.api.schemas import DatabaseHealthResponse, HealthResponse
from job_engine.database.connection import DatabaseConnectionError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/health", tags=["health"])


@router.get("", response_model=HealthResponse)
def health(settings: SettingsDep) -> HealthResponse:
    return HealthResponse(
        status="ok",
        app=settings.app.name,
        version=settings.app.version,
        environment=settings.app.environment,
        timestamp=datetime.now(timezone.utc),
    )


@router.get(
    "/db",
    response_model=DatabaseHealthResponse,
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": DatabaseHealthResponse}},
)
def database_health(db: DatabaseDep) -> DatabaseHealthResponse | JSONResponse:
    # Sync endpoint: FastAPI runs it in a worker thread, so blocking I/O is fine.
    try:
        result = db.check_connection()
    except DatabaseConnectionError as exc:
        logger.error("Database health check failed: %s", exc)
        body = DatabaseHealthResponse(
            status="error",
            database="unavailable",
            detail="Database connection failed; see server logs for details.",
        )
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content=body.model_dump())
    return DatabaseHealthResponse(
        status="ok",
        database="connected",
        database_name=result.database,
        server_version=result.server_version,
        latency_ms=result.latency_ms,
    )
