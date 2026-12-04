"""Search-engine discovery endpoints (M6). Results are leads, not job records."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from job_engine.api.dependencies import DbSessionDep
from job_engine.models import JobDiscoveryRun, SearchResult
from job_engine.models.enums import DiscoveryRunType, SearchResolution, SearchResultClass
from job_engine.services.search_discovery import SearchDiscoveryService, SearchNotAllowedError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/search", tags=["search"])


def get_search_service(request: Request) -> SearchDiscoveryService:
    return request.app.state.search


SearchDep = Annotated[SearchDiscoveryService, Depends(get_search_service)]


class SearchRunRequest(BaseModel):
    provider: str | None = Field(default=None, max_length=50)  # default: first available
    max_queries: int | None = Field(default=None, ge=1, le=100)
    dry_run: bool = False
    force: bool = False  # ignore the refresh interval (never the block cooldown)


@router.get("/plan")
def search_plan(service: SearchDep, provider: str | None = None) -> dict[str, Any]:
    return service.plan_status(provider)


def _run_in_background(service: SearchDiscoveryService, body: SearchRunRequest) -> None:
    try:
        service.run(provider=body.provider, max_queries=body.max_queries, force=body.force)
    except SearchNotAllowedError as exc:
        logger.warning("Search run refused: %s", exc)
    except Exception:
        logger.exception("Background search run failed")


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
def start_search_run(body: SearchRunRequest, service: SearchDep, session: DbSessionDep,
                     background: BackgroundTasks) -> dict[str, Any]:
    """Dry runs (at most ``search.max_dry_run_queries`` queries) are synchronous and
    write nothing; real runs execute in the background (see ``GET /search/runs``)."""
    body.provider = body.provider or service.default_provider()
    if body.provider not in service.providers:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            f"Search provider '{body.provider}' is not enabled")
    if body.dry_run:
        try:
            return service.run(provider=body.provider, max_queries=body.max_queries,
                               dry_run=True, force=body.force).as_dict()
        except SearchNotAllowedError as exc:
            raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    blocked = service.blocked_until(session, body.provider)
    if blocked is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Provider cooling down until {blocked.isoformat()}")
    if service.active_run(session) is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Another search run is in progress")
    background.add_task(_run_in_background, service, body)
    return {"status": "started", "provider": body.provider}


@router.get("/results")
def list_search_results(
    session: DbSessionDep,
    classification: SearchResultClass | None = None,
    resolution: SearchResolution | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    stmt = select(SearchResult)
    if classification is not None:
        stmt = stmt.where(SearchResult.classification == classification)
    if resolution is not None:
        stmt = stmt.where(SearchResult.resolution == resolution)
    if q:
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(or_(SearchResult.canonical_url.ilike(pattern), SearchResult.title.ilike(pattern)))
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = session.scalars(stmt.order_by(SearchResult.last_seen_at.desc(), SearchResult.id)
                           .limit(limit).offset(offset))
    return {"total": total, "limit": limit, "offset": offset, "items": [{
        "id": str(r.id), "query": r.search_query.query_text, "provider": r.provider,
        "rank": r.rank, "url": r.canonical_url, "title": r.title, "snippet": r.snippet,
        "classification": r.classification.value, "resolution": r.resolution.value,
        "company_id": str(r.company_id) if r.company_id else None,
        "career_source_id": str(r.career_source_id) if r.career_source_id else None,
        "details": r.details, "first_seen_at": r.first_seen_at, "last_seen_at": r.last_seen_at,
        "seen_count": r.seen_count,
    } for r in rows]}


@router.get("/runs")
def list_search_runs(session: DbSessionDep,
                     limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[dict[str, Any]]:
    runs = session.scalars(select(JobDiscoveryRun)
                           .where(JobDiscoveryRun.run_type == DiscoveryRunType.SEARCH_DISCOVERY)
                           .order_by(JobDiscoveryRun.started_at.desc()).limit(limit))
    return [{"id": str(r.id), "status": r.status.value, "started_at": r.started_at,
             "completed_at": r.completed_at, "error_summary": r.error_summary,
             "metadata": r.run_metadata} for r in runs]
