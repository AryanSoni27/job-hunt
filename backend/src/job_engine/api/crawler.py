"""Custom career-page crawler endpoints (M7)."""

from __future__ import annotations

import logging
import uuid
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from job_engine.api.dependencies import DbSessionDep
from job_engine.crawler.extract import validate_rules
from job_engine.crawler.strategies import strategy_names
from job_engine.models import CompanyCareerSource, JobDiscoveryRun
from job_engine.models.enums import CareerSourceType, CrawlStatus, DiscoveryRunType
from job_engine.services.career_crawl import CareerCrawlService, CrawlNotAllowedError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/crawler", tags=["crawler"])


def get_crawl_service(request: Request) -> CareerCrawlService:
    return request.app.state.crawler


CrawlDep = Annotated[CareerCrawlService, Depends(get_crawl_service)]


class CrawlRunRequest(BaseModel):
    source_ids: list[uuid.UUID] | None = Field(default=None, max_length=200)
    company_id: uuid.UUID | None = None
    dry_run: bool = False
    limit: int | None = Field(default=None, ge=1, le=200)


class PreviewRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2000)
    rules: dict[str, str] | None = None


class RulesUpdate(BaseModel):
    rules: dict[str, str]


@router.get("/sources")
def list_crawl_sources(session: DbSessionDep, crawl_status: CrawlStatus | None = None,
                       limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict[str, Any]:
    stmt = (select(CompanyCareerSource).options(joinedload(CompanyCareerSource.company))
            .where(CompanyCareerSource.source_type == CareerSourceType.CAREER_PAGE)
            .order_by(CompanyCareerSource.created_at).limit(limit))
    if crawl_status is not None:
        stmt = stmt.where(CompanyCareerSource.last_crawl_status == crawl_status)
    items = []
    for s in session.scalars(stmt).unique():
        eligible = (s.is_active and s.review_status.value == "verified" and s.company.is_active
                    and s.company.review_status.value == "verified")
        items.append({"id": str(s.id), "company_id": str(s.company_id), "company": s.company.name,
                      "url": s.source_url, "eligible": eligible, "review_status": s.review_status.value,
                      "company_review_status": s.company.review_status.value,
                      "last_crawl_status": s.last_crawl_status.value if s.last_crawl_status else None,
                      "last_checked_at": s.last_checked_at, "last_error": s.last_error,
                      "crawl_rules": s.crawl_rules})
    return {"strategies": strategy_names(), "items": items}


@router.put("/sources/{source_id}/rules")
def set_crawl_rules(source_id: uuid.UUID, body: RulesUpdate, session: DbSessionDep) -> dict[str, Any]:
    source = session.get(CompanyCareerSource, source_id)
    if source is None or source.source_type != CareerSourceType.CAREER_PAGE:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Career-page source not found")
    try:
        source.crawl_rules = validate_rules(body.rules)
    except ValueError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    session.commit()
    return {"id": str(source.id), "crawl_rules": source.crawl_rules}


@router.post("/preview")
def preview_url(body: PreviewRequest, service: CrawlDep) -> dict[str, Any]:
    """Crawl a URL you provide, within the normal limits and safety checks. Writes nothing."""
    if body.rules:
        try:
            validate_rules(body.rules)
        except ValueError as exc:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    report = service.preview_url(body.url, body.rules)
    return report.__dict__


def _run_in_background(service: CareerCrawlService, run_id: uuid.UUID, body: CrawlRunRequest) -> None:
    try:
        service.execute_run(run_id, source_ids=body.source_ids, company_id=body.company_id, limit=body.limit)
    except Exception:
        logger.exception("Background crawl run %s failed", run_id)


@router.post("/runs", status_code=status.HTTP_202_ACCEPTED)
def start_crawl_run(body: CrawlRunRequest, service: CrawlDep,
                    background: BackgroundTasks) -> dict[str, Any]:
    """Dry runs (at most ``crawler.max_dry_run_sources``) are synchronous and write
    nothing; real runs execute in the background (see ``GET /crawler/runs``)."""
    if body.dry_run:
        return service.dry_run(source_ids=body.source_ids, company_id=body.company_id,
                               limit=body.limit).as_dict()
    try:
        run_id = service.start_run(source_ids=body.source_ids, company_id=body.company_id)
    except CrawlNotAllowedError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    background.add_task(_run_in_background, service, run_id, body)
    return {"status": "started", "run_id": str(run_id)}


@router.get("/runs")
def list_crawl_runs(session: DbSessionDep,
                    limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[dict[str, Any]]:
    runs = session.scalars(select(JobDiscoveryRun)
                           .where(JobDiscoveryRun.run_type == DiscoveryRunType.CAREER_CRAWL)
                           .order_by(JobDiscoveryRun.started_at.desc()).limit(limit))
    return [{"id": str(r.id), "status": r.status.value, "started_at": r.started_at,
             "completed_at": r.completed_at, "jobs_discovered": r.jobs_discovered,
             "jobs_inserted": r.jobs_inserted, "jobs_updated": r.jobs_updated,
             "error_summary": r.error_summary, "metadata": r.run_metadata} for r in runs]
