"""REST API routers. Mounted under the configured prefix (default ``/api``)."""

from fastapi import APIRouter

from job_engine.api.health import router as health_router

api_router = APIRouter()
api_router.include_router(health_router)

__all__ = ["api_router"]
