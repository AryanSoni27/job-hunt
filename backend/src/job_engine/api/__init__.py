"""REST API routers. Mounted under the configured prefix (default ``/api``)."""

from fastapi import APIRouter

from job_engine.api.candidates import router as candidates_router
from job_engine.api.collection import router as collection_router
from job_engine.api.companies import router as companies_router
from job_engine.api.crawler import router as crawler_router
from job_engine.api.dashboard import jobs_router as job_browse_router
from job_engine.api.dashboard import router as dashboard_router
from job_engine.api.health import router as health_router
from job_engine.api.jobs import router as jobs_router
from job_engine.api.matching import router as matching_router
from job_engine.api.pipeline import router as pipeline_router
from job_engine.api.reports import router as reports_router
from job_engine.api.search import router as search_router

api_router = APIRouter()
api_router.include_router(health_router)
api_router.include_router(collection_router)
api_router.include_router(companies_router)
api_router.include_router(search_router)
api_router.include_router(crawler_router)
api_router.include_router(jobs_router)
api_router.include_router(job_browse_router)  # after jobs_router: /jobs/{job_id} must not shadow /jobs/duplicates
api_router.include_router(dashboard_router)
api_router.include_router(candidates_router)
api_router.include_router(matching_router)
api_router.include_router(reports_router)
api_router.include_router(pipeline_router)

__all__ = ["api_router"]
