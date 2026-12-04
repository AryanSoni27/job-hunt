"""REST API routers. Mounted under the configured prefix (default ``/api``)."""

from fastapi import APIRouter

from job_engine.api.collection import router as collection_router
from job_engine.api.health import router as health_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(collection_router)

__all__ = ["api_router"]
