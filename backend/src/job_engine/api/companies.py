"""Company registry and company discovery endpoints (M5).

Single-record changes only (no bulk update/delete endpoints) to avoid accidental
mass changes; companies and sources are deactivated, never deleted.
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from job_engine.api.dependencies import DbSessionDep
from job_engine.ats import get_adapter
from job_engine.ats.base import PayloadError, UnsupportedProviderError
from job_engine.discovery import CompanyCandidate, discovery_sources
from job_engine.discovery.csv_import import CsvFormatError
from job_engine.models import Company, CompanyCareerSource, Job, JobDiscoveryRun
from job_engine.models.enums import DiscoveryRunType, DiscoverySource, JobStatus, ReviewStatus
from job_engine.services.ats_detection import DetectedBoard, board_url, detect_board
from job_engine.services.company_discovery import (
    CompanyDiscoveryService,
    DetectionTarget,
    UnknownDiscoverySourceError,
)
from job_engine.services.company_registry import add_career_source, upsert_candidate
from job_engine.utils.text import company_match_key, company_name_problem
from job_engine.utils.urls import canonical_url, company_domain

logger = logging.getLogger(__name__)
router = APIRouter(tags=["companies"])
COMPANY_RUN_TYPES = (DiscoveryRunType.COMPANY_IMPORT, DiscoveryRunType.COMPANY_DISCOVERY,
                     DiscoveryRunType.CAREER_DETECTION)
MAX_SYNC_DETECTION = 5


def get_discovery_service(request: Request) -> CompanyDiscoveryService:
    return request.app.state.discovery


DiscoveryDep = Annotated[CompanyDiscoveryService, Depends(get_discovery_service)]


# ------------------------------------------------------------- schemas ---
class CompanyFields(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    website_url: str | None = Field(default=None, max_length=500)
    careers_url: str | None = Field(default=None, max_length=1000)
    description: str | None = Field(default=None, max_length=5000)
    industry: str | None = Field(default=None, max_length=150)
    company_size: str | None = Field(default=None, max_length=50)
    headquarters_location: str | None = Field(default=None, max_length=255)
    country: str | None = Field(default=None, max_length=100)


class CompanyCreate(CompanyFields):
    name: str = Field(min_length=1, max_length=255)


class CompanyUpdate(CompanyFields):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    review_status: ReviewStatus | None = None
    review_notes: str | None = Field(default=None, max_length=2000)
    is_active: bool | None = None


class SourceCreate(BaseModel):
    url: str | None = Field(default=None, max_length=1000)
    provider: str | None = Field(default=None, max_length=50)
    board_identifier: str | None = Field(default=None, max_length=255)
    review_status: ReviewStatus = ReviewStatus.VERIFIED  # manual additions are trusted


class SourceUpdate(BaseModel):
    is_active: bool | None = None
    review_status: ReviewStatus | None = None
    board_identifier: str | None = Field(default=None, min_length=1, max_length=255)


class DiscoveryRunRequest(BaseModel):
    source: str = Field(max_length=100)
    limit: int | None = Field(default=None, ge=1)
    dry_run: bool = False


class DetectionRequest(BaseModel):
    company_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    limit: int | None = Field(default=None, ge=1)
    include_with_sources: bool = False
    dry_run: bool = False


# ----------------------------------------------------------- serializers ---
def source_dict(source: CompanyCareerSource) -> dict[str, Any]:
    return {
        "id": str(source.id), "company_id": str(source.company_id),
        "source_type": source.source_type.value,
        "provider": source.ats_provider.normalized_name if source.ats_provider else None,
        "board_identifier": source.board_identifier, "source_url": source.source_url,
        "is_active": source.is_active, "review_status": source.review_status.value,
        "detection_method": source.detection_method, "detection_details": source.detection_details,
        "last_checked_at": source.last_checked_at,
        "last_successful_fetch_at": source.last_successful_fetch_at,
        "last_error": source.last_error, "created_at": source.created_at,
    }


def company_dict(company: Company, *, detail: bool = False) -> dict[str, Any]:
    data = {
        "id": str(company.id), "name": company.name, "normalized_name": company.normalized_name,
        "website_url": company.website_url, "website_domain": company.website_domain,
        "careers_url": company.careers_url, "industry": company.industry,
        "company_size": company.company_size, "headquarters_location": company.headquarters_location,
        "country": company.country, "is_active": company.is_active,
        "discovery_source": company.discovery_source.value,
        "review_status": company.review_status.value, "review_notes": company.review_notes,
        "reviewed_at": company.reviewed_at, "created_at": company.created_at,
        "updated_at": company.updated_at,
    }
    if detail:
        data["description"] = company.description
        data["career_sources"] = [source_dict(s) for s in company.career_sources]
        data["provenance"] = [
            {"discovery_source": r.discovery_source.value, "source_name": r.source_name,
             "source_reference": r.source_reference, "discovery_run_id":
                 str(r.discovery_run_id) if r.discovery_run_id else None,
             "created_at": r.created_at}
            for r in sorted(company.discovery_records, key=lambda r: r.created_at, reverse=True)[:50]
        ]
    return data


def _load_company(session: Session, company_id: uuid.UUID) -> Company:
    company = session.scalar(
        select(Company).where(Company.id == company_id).options(
            selectinload(Company.career_sources).selectinload(CompanyCareerSource.ats_provider),
            selectinload(Company.discovery_records)))
    if company is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Company not found")
    return company


# ------------------------------------------------------------ companies ---
@router.get("/companies")
def list_companies(
    session: DbSessionDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
    review_status: ReviewStatus | None = None,
    is_active: bool | None = None,
    discovery_source: DiscoverySource | None = None,
    has_sources: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> dict[str, Any]:
    stmt = select(Company)
    if q:
        pattern = f"%{q.strip().casefold()}%"
        stmt = stmt.where(or_(Company.normalized_name.like(pattern),
                              Company.website_domain.like(pattern)))
    if review_status is not None:
        stmt = stmt.where(Company.review_status == review_status)
    if is_active is not None:
        stmt = stmt.where(Company.is_active.is_(is_active))
    if discovery_source is not None:
        stmt = stmt.where(Company.discovery_source == discovery_source)
    if has_sources is not None:
        has = exists().where(CompanyCareerSource.company_id == Company.id)
        stmt = stmt.where(has if has_sources else ~has)
    total = session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = session.scalars(stmt.order_by(Company.name, Company.id).limit(limit).offset(offset)).all()
    ids = [c.id for c in rows]
    sources = dict(session.execute(select(CompanyCareerSource.company_id, func.count())
                                   .where(CompanyCareerSource.company_id.in_(ids))
                                   .group_by(CompanyCareerSource.company_id)).all()) if ids else {}
    jobs = dict(session.execute(select(Job.company_id, func.count()).where(
        Job.company_id.in_(ids), Job.status == JobStatus.ACTIVE).group_by(Job.company_id)).all()) if ids else {}
    return {"total": total, "limit": limit, "offset": offset,
            "items": [company_dict(c) | {"source_count": sources.get(c.id, 0), "active_jobs": jobs.get(c.id, 0)}
                      for c in rows]}


@router.get("/companies/{company_id}")
def get_company(company_id: uuid.UUID, session: DbSessionDep) -> dict[str, Any]:
    return company_dict(_load_company(session, company_id), detail=True)


@router.post("/companies", status_code=status.HTTP_201_CREATED)
def create_company(body: CompanyCreate, session: DbSessionDep) -> dict[str, Any]:
    """Manual addition: stored as verified, with ``manual:api`` provenance."""
    if problem := company_name_problem(body.name):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, problem)
    domain = None
    if body.website_url:
        domain = company_domain(body.website_url)
        if domain is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                                "website_url must be the company's own public website")
    domain = domain or company_domain(body.careers_url)
    if domain:
        existing = session.scalar(select(Company).where(Company.website_domain == domain))
    else:
        existing = session.scalar(select(Company).where(
            Company.normalized_name == company_match_key(body.name)).limit(1))
    if existing is not None:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            {"message": "Company already exists", "company_id": str(existing.id)})
    candidate = CompanyCandidate(**body.model_dump(), source_reference=f"api:{uuid.uuid4()}")
    outcome = upsert_candidate(session, candidate, discovery_source=DiscoverySource.MANUAL,
                               source_name="manual:api", review_status=ReviewStatus.VERIFIED,
                               run_id=None)
    if outcome.action != "inserted":
        session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT,
                            {"message": "Company could not be added", "reasons": outcome.reasons,
                             "company_id": outcome.company_id})
    session.commit()
    return {**company_dict(_load_company(session, uuid.UUID(outcome.company_id)), detail=True),
            "notes": outcome.reasons}


@router.patch("/companies/{company_id}")
def update_company(company_id: uuid.UUID, body: CompanyUpdate, session: DbSessionDep) -> dict[str, Any]:
    company = _load_company(session, company_id)
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes:
        problem = company_name_problem(changes["name"])
        if problem:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, problem)
        company.name = " ".join(changes.pop("name").split())
        company.normalized_name = company_match_key(company.name)
    if "website_url" in changes:
        url = changes.pop("website_url")
        domain = company_domain(url) if url else None
        if url and domain is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                                "website_url must be the company's own public website")
        company.website_url = canonical_url(url, keep_query=False) if url else None
        company.website_domain = domain
    if "careers_url" in changes:
        url = changes.pop("careers_url")
        if url and canonical_url(url) is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid careers_url")
        company.careers_url = canonical_url(url) if url else None
    if "review_status" in changes:
        value = changes.pop("review_status")
        if value is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "review_status cannot be null")
        company.review_status = value
        company.reviewed_at = datetime.now(timezone.utc)
    if "is_active" in changes:
        value = changes.pop("is_active")
        if value is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "is_active cannot be null")
        company.is_active = value
    for field_name, value in changes.items():  # plain descriptive fields
        setattr(company, field_name, value)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Another company already uses this domain/name") from None
    return company_dict(_load_company(session, company_id), detail=True)


# -------------------------------------------------------- career sources ---
@router.get("/companies/{company_id}/sources")
def list_company_sources(company_id: uuid.UUID, session: DbSessionDep) -> list[dict[str, Any]]:
    return [source_dict(s) for s in _load_company(session, company_id).career_sources]


def _manual_board(provider: str, board: str) -> DetectedBoard:
    adapter = get_adapter(provider)
    if adapter is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"Unknown provider '{provider}'")
    try:
        adapter.build_url(board)
    except UnsupportedProviderError:
        pass  # recorded but never collected
    except (PayloadError, ValueError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    # Round-trip through the detector: the board URL must point back to this exact board.
    found = detect_board(board_url(provider, board))
    if found is None or (found.provider_key, found.board_identifier.lower()) != (provider, board.lower()):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            f"'{board[:80]}' is not a valid {provider} board identifier")
    return found


@router.post("/companies/{company_id}/sources", status_code=status.HTTP_201_CREATED)
def add_company_source(company_id: uuid.UUID, body: SourceCreate,
                       session: DbSessionDep) -> dict[str, Any]:
    company = _load_company(session, company_id)
    if body.provider or body.board_identifier:
        if not (body.provider and body.board_identifier):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                                "provider and board_identifier must be given together")
        board = _manual_board(body.provider, body.board_identifier.strip())
        result = add_career_source(session, company, board=board, method="manual",
                                   review_status=body.review_status)
    elif body.url:
        result = add_career_source(session, company, url=body.url, method="manual",
                                   review_status=body.review_status)
    else:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            "give url, or provider + board_identifier")
    if result.status == "invalid":
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, result.message)
    if result.status == "conflict":
        raise HTTPException(status.HTTP_409_CONFLICT, result.as_dict())
    session.commit()
    source = session.get(CompanyCareerSource, uuid.UUID(result.source_id))
    return {**source_dict(source), "result": result.status}


@router.patch("/career-sources/{source_id}")
def update_career_source(source_id: uuid.UUID, body: SourceUpdate,
                         session: DbSessionDep) -> dict[str, Any]:
    source = session.get(CompanyCareerSource, source_id)
    if source is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Career source not found")
    changes = body.model_dump(exclude_unset=True)
    if changes.get("is_active") is not None:
        source.is_active = changes["is_active"]
    if changes.get("review_status") is not None:
        source.review_status = changes["review_status"]
    if changes.get("board_identifier"):
        if source.ats_provider is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                                "only ATS-board sources have a board identifier")
        board = _manual_board(source.ats_provider.normalized_name, changes["board_identifier"].strip())
        source.board_identifier, source.source_url = board.board_identifier, board.source_url
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Another source already uses this board") from None
    return source_dict(source)


# ------------------------------------------------------------- discovery ---
@router.post("/companies/import-csv")
def import_company_csv(
    service: DiscoveryDep,
    csv_text: Annotated[str, Body(media_type="text/csv")],
    filename: Annotated[str, Query(min_length=1, max_length=80, pattern=r"^[\w .()-]+$")] = "upload.csv",
    dry_run: bool = False,
    mark_verified: bool = False,
) -> dict[str, Any]:
    """Body is the raw CSV (``Content-Type: text/csv``). Rows are pending_review
    unless ``mark_verified=true`` (you vouch for the list)."""
    try:
        report = service.import_csv(csv_text, filename=filename, dry_run=dry_run,
                                    mark_verified=mark_verified)
    except (CsvFormatError, ValueError) as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from None
    return report.as_dict()


@router.get("/discovery/sources")
def list_discovery_sources() -> list[dict[str, str]]:
    return [s.describe() for s in discovery_sources()]


@router.post("/discovery/runs")
def run_discovery_source(body: DiscoveryRunRequest, service: DiscoveryDep) -> dict[str, Any]:
    try:
        report = service.run_directory(body.source, limit=body.limit, dry_run=body.dry_run)
    except UnknownDiscoverySourceError:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                            f"Unknown discovery source '{body.source}'") from None
    return report.as_dict()


def _detect_in_background(service: CompanyDiscoveryService, targets: list[DetectionTarget],
                          run_id: uuid.UUID) -> None:
    try:
        service.execute_detection(targets, run_id=run_id, dry_run=False)
    except Exception:  # recorded on the run where possible; keep the server alive
        logger.exception("Background career detection %s failed", run_id)


@router.post("/discovery/detect-careers", status_code=status.HTTP_202_ACCEPTED)
def detect_careers(body: DetectionRequest, service: DiscoveryDep,
                   background: BackgroundTasks) -> dict[str, Any]:
    """Find careers pages / ATS boards for companies (no job collection). Dry runs
    are synchronous and limited to a few companies."""
    targets = service.prepare_detection(company_ids=body.company_ids, limit=body.limit,
                                        include_with_sources=body.include_with_sources)
    if body.dry_run:
        return service.execute_detection(targets[:MAX_SYNC_DETECTION], run_id=None,
                                          dry_run=True).as_dict()
    if not targets:
        return {"run_id": None, "companies": 0, "message": "No companies need detection"}
    run_id = service.start_detection_run(targets)
    background.add_task(_detect_in_background, service, targets, run_id)
    return {"run_id": str(run_id), "companies": len(targets)}


@router.post("/companies/{company_id}/detect-careers")
def detect_company_careers(company_id: uuid.UUID, service: DiscoveryDep, session: DbSessionDep,
                           dry_run: bool = False) -> dict[str, Any]:
    _load_company(session, company_id)
    session.close()  # detection uses its own sessions
    report = service.detect_careers(company_ids=[company_id], dry_run=dry_run,
                                    include_with_sources=True)
    return report.as_dict()


@router.get("/discovery/runs")
def list_discovery_runs(session: DbSessionDep,
                        limit: Annotated[int, Query(ge=1, le=100)] = 20) -> list[dict[str, Any]]:
    runs = session.scalars(select(JobDiscoveryRun)
                           .where(JobDiscoveryRun.run_type.in_(COMPANY_RUN_TYPES))
                           .order_by(JobDiscoveryRun.started_at.desc()).limit(limit))
    return [{"id": str(r.id), "run_type": r.run_type.value, "status": r.status.value,
             "started_at": r.started_at, "completed_at": r.completed_at,
             "companies_processed": r.companies_processed,
             "sources_processed": r.sources_processed, "error_summary": r.error_summary,
             "metadata": r.run_metadata} for r in runs]
