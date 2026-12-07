"""Dashboard read endpoints and application tracking (M10).

Thin routers over ``services/dashboard.py`` and ``services/applications.py``.
Every list is paginated; aggregates are computed in SQL.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, status
from pydantic import ValidationError

from job_engine.api.dependencies import DbSessionDep, SettingsDep
from job_engine.models import JobApplication
from job_engine.models.enums import (
    ApplicationStatus,
    JobChangeType,
    JobStatus,
    MatchRecommendation,
    RemoteType,
)
from job_engine.services import applications as apps
from job_engine.services import dashboard as dash

jobs_router = APIRouter(prefix="/jobs", tags=["jobs"])
router = APIRouter(tags=["dashboard"])

Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0, le=100_000)]


# ------------------------------------------------------------------ jobs (browse)
@jobs_router.get("/facets")
def job_facets(session: DbSessionDep) -> dict[str, Any]:
    """Filter options with counts (active, non-duplicate jobs)."""
    return dash.job_facets(session)


@jobs_router.get("")
def list_jobs(
    session: DbSessionDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
    search_description: bool = True,
    country: Annotated[str | None, Query(max_length=100)] = None,
    location: Annotated[str | None, Query(max_length=200)] = None,
    remote_type: RemoteType | None = None,
    employment_type: Annotated[str | None, Query(max_length=32)] = None,
    job_status: Annotated[JobStatus | Literal["all"], Query(alias="status")] = JobStatus.ACTIVE,
    provider: Annotated[str | None, Query(max_length=100)] = None,
    company_id: uuid.UUID | None = None,
    max_experience: Annotated[Decimal | None, Query(ge=0, le=50)] = None,
    include_unknown_experience: bool = True,
    min_score: Annotated[float | None, Query(ge=0, le=100)] = None,
    recommendation: MatchRecommendation | None = None,
    first_seen_days: Annotated[int | None, Query(ge=1, le=365)] = None,
    include_duplicates: bool = False,
    sort: dash.SortKey = "first_seen",
    order: Literal["asc", "desc"] = "desc",
    profile_id: uuid.UUID | None = None,
    limit: Limit = 25,
    offset: Offset = 0,
) -> dict[str, Any]:
    """Searchable, filterable, sorted job inventory (server-side pagination).
    ``country=unknown`` / ``employment_type=unknown`` select jobs where it is not stated.
    ``q`` matches title/company (substring) and, unless ``search_description=false``, whole
    words in the description (``java`` does not match "JavaScript")."""
    f = dash.JobFilters(q=q, search_description=search_description, country=country, location=location, remote_type=remote_type,
                        employment_type=employment_type, status=job_status, provider=provider,
                        company_id=company_id, max_experience=max_experience,
                        include_unknown_experience=include_unknown_experience, min_score=min_score,
                        recommendation=recommendation.value if recommendation else None,
                        first_seen_days=first_seen_days, include_duplicates=include_duplicates,
                        sort=sort, order=order, limit=limit, offset=offset)
    return dash.list_jobs(session, f, profile_id)


@jobs_router.get("/{job_id}")
def job_detail(job_id: uuid.UUID, session: DbSessionDep, profile_id: uuid.UUID | None = None) -> dict[str, Any]:
    data = dash.job_detail(session, job_id, profile_id)
    if data is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Job not found")
    return data


# ------------------------------------------------------------------ overview / analytics / history
@router.get("/overview")
def overview(session: DbSessionDep, profile_id: uuid.UUID | None = None) -> dict[str, Any]:
    return dash.overview(session, profile_id)


@router.get("/analytics")
def analytics(session: DbSessionDep, days: Annotated[int, Query(ge=7, le=180)] = 30,
              profile_id: uuid.UUID | None = None) -> dict[str, Any]:
    return dash.analytics(session, days, profile_id)


@router.get("/history")
def history(session: DbSessionDep, change_type: JobChangeType | None = None,
            q: Annotated[str | None, Query(max_length=200)] = None,
            days: Annotated[int | None, Query(ge=1, le=365)] = None,
            limit: Limit = 50, offset: Offset = 0) -> dict[str, Any]:
    """Job changes and lifecycle events across all jobs, newest first."""
    return dash.list_history(session, change_type=change_type, q=q, days=days, limit=limit, offset=offset)


@router.get("/ats-providers")
def ats_providers(session: DbSessionDep) -> list[dict[str, Any]]:
    return dash.ats_providers(session)


# ------------------------------------------------------------------ applications (manual tracking)
def _app_error(exc: Exception) -> HTTPException:
    if isinstance(exc, ValidationError):
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,
                             [{"loc": list(e["loc"]), "msg": e["msg"]} for e in exc.errors()])
    code = status.HTTP_409_CONFLICT if isinstance(exc, apps.ApplicationConflictError) \
        else status.HTTP_422_UNPROCESSABLE_CONTENT
    return HTTPException(code, str(exc))


@router.get("/applications")
def list_applications(session: DbSessionDep, app_status: Annotated[ApplicationStatus | None, Query(alias="status")] = None,
                      profile_id: uuid.UUID | None = None, limit: Limit = 50, offset: Offset = 0) -> dict[str, Any]:
    return apps.list_applications(session, status=app_status, profile_id=profile_id, limit=limit, offset=offset)


@router.post("/applications", status_code=status.HTTP_201_CREATED)
def create_application(body: apps.ApplicationCreate, session: DbSessionDep) -> dict[str, Any]:
    """Track an application you made yourself. Nothing is submitted anywhere."""
    try:
        app = apps.create_application(session, body)
    except apps.ApplicationError as exc:
        session.rollback()
        raise _app_error(exc) from None
    session.commit()
    return dash.application_dict(app)


@router.patch("/applications/{application_id}")
def update_application(application_id: uuid.UUID, body: apps.ApplicationUpdate,
                       session: DbSessionDep) -> dict[str, Any]:
    app = session.get(JobApplication, application_id)
    if app is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Application not found")
    try:
        apps.update_application(session, app, body.model_dump(exclude_unset=True))
    except apps.ApplicationError as exc:
        session.rollback()
        raise _app_error(exc) from None
    session.commit()
    return dash.application_dict(app)


# ------------------------------------------------------------------ safe settings
@router.get("/settings/public")
def public_settings(settings: SettingsDep, request: Request) -> dict[str, Any]:
    """Configuration that is safe to show: no database URL, credentials or paths."""
    matching = getattr(request.app.state, "matching", None)
    return {
        "app": {"name": settings.app.name, "version": settings.app.version,
                "environment": settings.app.environment},
        "collection": settings.collection.model_dump(),
        "crawler": settings.crawler.model_dump(),
        "search": {k: v for k, v in settings.search.model_dump().items()
                   if k in ("enabled_providers", "max_queries_per_run", "results_per_query",
                            "delay_between_queries_seconds", "refresh_after_hours")},
        "lifecycle": settings.lifecycle.model_dump(),
        "dedupe": settings.dedupe.model_dump(),
        "matching": {k: v for k, v in settings.matching.model_dump().items()
                     if k in ("weights", "recommendation", "missing_required_penalty",
                              "max_missing_required_penalty", "min_prescore_for_ai",
                              "experience_tolerance_years", "salary_tolerance")},
        "reports": settings.reports.model_dump(),
        "pipeline": settings.pipeline.model_dump(),
        "email": settings.email.model_dump(),  # host/port/TLS only; credentials live in the environment
        "claude": {k: v for k, v in settings.claude.model_dump().items() if k != "command"}
        | {"available": bool(matching and matching.cli.available())},
    }
