"""Read-only queries for the dashboard (M10): job browsing, overview, analytics,
history and provider status. Everything is paginated or aggregated in SQL; no
endpoint returns whole tables. Values are shown as stored: missing data stays
``None`` (the UI labels it "not stated").
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Select, and_, case, func, literal, or_, select
from sqlalchemy.orm import Session, aliased

from job_engine.ats import provider_support
from job_engine.models import (
    AtsProvider,
    CandidateProfile,
    Company,
    CompanyCareerSource,
    Job,
    JobApplication,
    JobDiscoveryRun,
    JobMatchResult,
    JobMatchTask,
    JobSourceHistory,
)
from job_engine.models.enums import (
    CareerSourceType,
    JobChangeType,
    JobStatus,
    MatchTaskStatus,
    RemoteType,
    ReviewStatus,
)

SortKey = Literal["first_seen", "posted", "score", "company", "title"]
CAREER_PAGE = "career_page"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _f(v: Decimal | None) -> float | None:
    return None if v is None else float(v)


def _like(text: str) -> str:
    escaped = text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _word_regex(text: str) -> str | None:
    """PostgreSQL ARE matching ``text`` as whole word(s), case-insensitively via ``~*``.

    ``java`` matches "Java" and "Java/Go" but not "JavaScript"; ``spring boot`` allows any
    whitespace between the words; punctuation is literal (``c++``, ``node.js``)."""
    words = "".join(ch if ch.isprintable() else " " for ch in text).split()
    if not words:
        return None
    body = r"\s+".join(re.sub(r"(\W)", r"\\\1", w) for w in words)
    start = r"\m" if re.match(r"\w", words[0]) else ""
    end = r"\M" if re.search(r"\w$", words[-1]) else ""
    return f"{start}{body}{end}"


def active_profile_id(session: Session, profile_id: uuid.UUID | None = None) -> uuid.UUID | None:
    """The given profile, else the single active profile, else None."""
    if profile_id is not None:
        return profile_id
    ids = session.scalars(select(CandidateProfile.id).where(CandidateProfile.is_active).limit(2)).all()
    return ids[0] if len(ids) == 1 else None


# ------------------------------------------------------------------ jobs
@dataclass
class JobFilters:
    q: str | None = None
    search_description: bool = True  # q also matches whole words in the job description
    country: str | None = None
    location: str | None = None
    remote_type: RemoteType | None = None
    employment_type: str | None = None
    status: JobStatus | Literal["all"] = JobStatus.ACTIVE
    provider: str | None = None  # ATS normalized name, or "career_page"
    company_id: uuid.UUID | None = None
    max_experience: Decimal | None = None  # jobs whose stated minimum <= this
    include_unknown_experience: bool = True
    min_score: float | None = None
    recommendation: str | None = None
    first_seen_days: int | None = None
    include_duplicates: bool = False
    sort: SortKey = "first_seen"
    order: Literal["asc", "desc"] = "desc"
    limit: int = 25
    offset: int = 0


def _job_query(f: JobFilters, profile_id: uuid.UUID | None, now: datetime) -> Select:
    provider = aliased(AtsProvider)
    match_on = and_(JobMatchResult.job_id == Job.id, JobMatchResult.is_latest,
                    JobMatchResult.candidate_profile_id == profile_id) if profile_id else literal(False)
    stmt = (select(Job, Company.name, provider.name, provider.normalized_name, CompanyCareerSource.source_type,
                   JobMatchResult.overall_score, JobMatchResult.recommendation)
            .join(Company, Company.id == Job.company_id)
            .outerjoin(CompanyCareerSource, CompanyCareerSource.id == Job.career_source_id)
            .outerjoin(provider, provider.id == CompanyCareerSource.ats_provider_id)
            .outerjoin(JobMatchResult, match_on))
    if f.status != "all":
        stmt = stmt.where(Job.status == f.status)
    if not f.include_duplicates:
        stmt = stmt.where(Job.duplicate_of_job_id.is_(None))
    if f.q:
        pattern = _like(f.q)
        matches = [Job.title.ilike(pattern, escape="\\"), Company.name.ilike(pattern, escape="\\")]
        if f.search_description and (word := _word_regex(f.q)):
            matches.append(Job.description_text.op("~*")(word))
        stmt = stmt.where(or_(*matches))
    if f.country:
        stmt = stmt.where(Job.country.is_(None)) if f.country == "unknown" else stmt.where(Job.country == f.country)
    if f.location:
        stmt = stmt.where(Job.location.ilike(_like(f.location), escape="\\"))
    if f.remote_type is not None:
        stmt = stmt.where(Job.remote_type == f.remote_type)
    if f.employment_type:
        stmt = (stmt.where(Job.employment_type.is_(None)) if f.employment_type == "unknown"
                else stmt.where(Job.employment_type == f.employment_type))
    if f.provider:
        stmt = (stmt.where(CompanyCareerSource.source_type == CareerSourceType.CAREER_PAGE)
                if f.provider == CAREER_PAGE else stmt.where(provider.normalized_name == f.provider))
    if f.company_id:
        stmt = stmt.where(Job.company_id == f.company_id)
    if f.max_experience is not None:
        cond = Job.experience_min_years <= f.max_experience
        stmt = stmt.where(or_(cond, Job.experience_min_years.is_(None)) if f.include_unknown_experience else cond)
    if f.min_score is not None and f.min_score > 0:
        stmt = stmt.where(JobMatchResult.overall_score >= f.min_score)
    if f.recommendation:
        stmt = stmt.where(JobMatchResult.recommendation == f.recommendation)
    if f.first_seen_days:
        stmt = stmt.where(Job.first_seen_at >= now - timedelta(days=f.first_seen_days))
    return stmt


def _order(stmt: Select, f: JobFilters) -> Select:
    desc = f.order == "desc"

    def o(col):
        return (col.desc() if desc else col.asc()).nulls_last()

    key = {"first_seen": Job.first_seen_at, "posted": Job.posted_at, "score": JobMatchResult.overall_score,
           "company": Company.name, "title": Job.title}[f.sort]
    return stmt.order_by(o(key), Job.first_seen_at.desc(), Job.id)


# Public names for reuse by reports (M11).
job_query = _job_query
order_jobs = _order


def job_brief(job: Job, company: str, provider_name: str | None, provider_key: str | None,
              source_type: Any, score: Decimal | None, recommendation: Any) -> dict[str, Any]:
    salary = None
    if job.salary_min is not None or job.salary_max is not None:
        salary = {"min": _f(job.salary_min), "max": _f(job.salary_max), "currency": job.salary_currency,
                  "period": job.salary_period.value if job.salary_period else None}
    return {
        "id": str(job.id), "title": job.title, "company": {"id": str(job.company_id), "name": company},
        "location": job.location, "city": job.city, "country": job.country,
        "remote_type": job.remote_type.value,
        "employment_type": job.employment_type.value if job.employment_type else None,
        "experience_min_years": _f(job.experience_min_years),
        "experience_max_years": _f(job.experience_max_years), "salary": salary,
        "posted_at": job.posted_at, "first_seen_at": job.first_seen_at, "last_seen_at": job.last_seen_at,
        "status": job.status.value,
        "source": {"provider": provider_name, "provider_key": provider_key,
                   "type": source_type.value if source_type else None},
        "application_url": job.application_url, "source_url": job.source_url,
        "duplicate_of_job_id": str(job.duplicate_of_job_id) if job.duplicate_of_job_id else None,
        "match": ({"score": float(score), "recommendation": recommendation.value}
                  if score is not None else None),
    }


def list_jobs(session: Session, f: JobFilters, profile_id: uuid.UUID | None = None) -> dict[str, Any]:
    pid = active_profile_id(session, profile_id)
    stmt = _job_query(f, pid, _now())
    total = session.scalar(select(func.count()).select_from(stmt.with_only_columns(Job.id).subquery())) or 0
    rows = session.execute(_order(stmt, f).limit(f.limit).offset(f.offset)).all()
    return {"total": total, "limit": f.limit, "offset": f.offset,
            "profile_id": str(pid) if pid else None, "items": [job_brief(*r) for r in rows]}


def job_facets(session: Session) -> dict[str, Any]:
    active = and_(Job.status == JobStatus.ACTIVE, Job.duplicate_of_job_id.is_(None))
    country = func.coalesce(Job.country, "unknown")
    countries = session.execute(select(country, func.count()).where(active).group_by(country)
                                .order_by(func.count().desc())).all()
    remote = session.execute(select(Job.remote_type, func.count()).where(active).group_by(Job.remote_type)).all()
    employment = session.execute(select(Job.employment_type, func.count()).where(active)
                                 .group_by(Job.employment_type)).all()
    pkey = func.coalesce(AtsProvider.normalized_name, CAREER_PAGE)
    plabel = func.coalesce(AtsProvider.name, "Career page")
    providers = session.execute(
        select(pkey, plabel, func.count())
        .select_from(Job).join(CompanyCareerSource, CompanyCareerSource.id == Job.career_source_id)
        .outerjoin(AtsProvider, AtsProvider.id == CompanyCareerSource.ats_provider_id)
        .where(active).group_by(pkey, plabel).order_by(func.count().desc())).all()
    statuses = session.execute(select(Job.status, func.count()).group_by(Job.status)).all()
    return {
        "countries": [{"value": c, "count": n} for c, n in countries],
        "remote_types": [{"value": r.value, "count": n} for r, n in remote],
        "employment_types": [{"value": e.value if e else "unknown", "count": n} for e, n in employment],
        "providers": [{"value": k, "label": label, "count": n} for k, label, n in providers],
        "statuses": [{"value": s.value, "count": n} for s, n in statuses],
    }


def job_detail(session: Session, job_id: uuid.UUID, profile_id: uuid.UUID | None = None) -> dict[str, Any] | None:
    pid = active_profile_id(session, profile_id)
    row = session.execute(_job_query(JobFilters(status="all", include_duplicates=True), pid, _now())
                          .where(Job.id == job_id)).first()
    if row is None:
        return None
    job = row[0]
    data = job_brief(*row)
    source = session.get(CompanyCareerSource, job.career_source_id) if job.career_source_id else None
    data.update({
        "normalized_title": job.normalized_title, "description_text": job.description_text,
        "state": job.state, "seniority_level": job.seniority_level.value if job.seniority_level else None,
        "canonical_url": job.canonical_url, "closed_at": job.closed_at,
        "external_job_id": job.external_job_id,
        "career_source": None if source is None else {
            "id": str(source.id), "url": source.source_url, "type": source.source_type.value,
            "board_identifier": source.board_identifier, "review_status": source.review_status.value},
        "match": None, "screening": None, "application": None,
    })
    if pid:
        from job_engine.services.matching import result_to_dict, task_to_dict
        result = session.scalar(select(JobMatchResult).where(
            JobMatchResult.job_id == job_id, JobMatchResult.candidate_profile_id == pid,
            JobMatchResult.is_latest))
        data["match"] = result_to_dict(result) if result else None
        task = session.scalar(select(JobMatchTask).where(
            JobMatchTask.job_id == job_id, JobMatchTask.candidate_profile_id == pid))
        data["screening"] = task_to_dict(task) if task else None
        app = session.scalar(select(JobApplication).where(
            JobApplication.job_id == job_id, JobApplication.candidate_profile_id == pid))
        data["application"] = application_dict(app) if app else None
    data["history"] = [history_dict(h) for h in session.scalars(
        select(JobSourceHistory).where(JobSourceHistory.job_id == job_id)
        .order_by(JobSourceHistory.discovered_at.desc()).limit(20))]
    return data


# ------------------------------------------------------------------ history / applications
def history_dict(h: JobSourceHistory, title: str | None = None, company: str | None = None) -> dict[str, Any]:
    out = {"id": h.id, "job_id": str(h.job_id), "change_type": h.change_type.value,
           "previous_values": h.previous_values, "new_values": h.new_values,
           "discovered_at": h.discovered_at,
           "discovery_run_id": str(h.discovery_run_id) if h.discovery_run_id else None}
    if title is not None:
        out["job"] = {"title": title, "company": company}
    return out


def list_history(session: Session, *, change_type: JobChangeType | None = None, q: str | None = None,
                 days: int | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    stmt = (select(JobSourceHistory, Job.title, Company.name)
            .join(Job, Job.id == JobSourceHistory.job_id).join(Company, Company.id == Job.company_id))
    if change_type is not None:
        stmt = stmt.where(JobSourceHistory.change_type == change_type)
    if q:
        pattern = _like(q)
        stmt = stmt.where(or_(Job.title.ilike(pattern, escape="\\"), Company.name.ilike(pattern, escape="\\")))
    if days:
        stmt = stmt.where(JobSourceHistory.discovered_at >= _now() - timedelta(days=days))
    total = session.scalar(select(func.count()).select_from(
        stmt.with_only_columns(JobSourceHistory.id).subquery())) or 0
    rows = session.execute(stmt.order_by(JobSourceHistory.discovered_at.desc(), JobSourceHistory.id.desc())
                           .limit(limit).offset(offset)).all()
    return {"total": total, "limit": limit, "offset": offset,
            "items": [history_dict(h, t, c) for h, t, c in rows]}


def application_dict(a: JobApplication, job: Job | None = None, company: str | None = None) -> dict[str, Any]:
    out = {"id": str(a.id), "job_id": str(a.job_id), "candidate_profile_id": str(a.candidate_profile_id),
           "status": a.application_status.value, "applied_at": a.applied_at,
           "resume_version": a.resume_version, "notes": a.notes, "follow_up_at": a.follow_up_at,
           "created_at": a.created_at, "updated_at": a.updated_at}
    if job is not None:
        out["job"] = {"title": job.title, "company": company, "location": job.location,
                      "status": job.status.value, "url": job.application_url or job.source_url}
    return out


# ------------------------------------------------------------------ overview / providers / analytics
def _runs(session: Session, limit: int) -> list[dict[str, Any]]:
    return [{"id": str(r.id), "run_type": r.run_type.value, "status": r.status.value,
             "started_at": r.started_at, "completed_at": r.completed_at,
             "sources_processed": r.sources_processed, "jobs_discovered": r.jobs_discovered,
             "jobs_inserted": r.jobs_inserted, "jobs_updated": r.jobs_updated, "jobs_failed": r.jobs_failed,
             "error_summary": r.error_summary}
            for r in session.scalars(select(JobDiscoveryRun).order_by(JobDiscoveryRun.started_at.desc()).limit(limit))]


def source_health(session: Session, now: datetime) -> dict[str, int]:
    stale_before = now - timedelta(days=3)
    s = CompanyCareerSource
    usable = and_(s.is_active, s.review_status == ReviewStatus.VERIFIED)
    row = session.execute(select(
        func.count().filter(usable),
        func.count().filter(usable, s.last_checked_at.is_(None)),
        func.count().filter(usable, s.last_error.is_not(None)),
        func.count().filter(usable, s.last_error.is_(None), s.last_successful_fetch_at >= stale_before),
        func.count().filter(usable, s.last_error.is_(None), s.last_successful_fetch_at < stale_before),
        func.count().filter(s.review_status == ReviewStatus.PENDING_REVIEW),
        func.count().filter(~s.is_active),
    )).one()
    keys = ("verified_active", "never_checked", "failing", "healthy", "stale", "pending_review", "inactive")
    return dict(zip(keys, row, strict=True))


def overview(session: Session, profile_id: uuid.UUID | None = None) -> dict[str, Any]:
    now = _now()
    pid = active_profile_id(session, profile_id)
    jobs = session.execute(select(
        func.count(),
        func.count().filter(Job.status == JobStatus.ACTIVE, Job.duplicate_of_job_id.is_(None)),
        func.count().filter(Job.status == JobStatus.EXPIRED),
        func.count().filter(Job.first_seen_at >= now - timedelta(days=1)),
        func.count().filter(Job.first_seen_at >= now - timedelta(days=7)),
        func.count().filter(Job.duplicate_of_job_id.is_not(None)),
    )).one()
    companies = session.execute(select(
        func.count(), func.count().filter(Company.review_status == ReviewStatus.VERIFIED),
        func.count().filter(Company.review_status == ReviewStatus.PENDING_REVIEW))).one()
    best: list[dict[str, Any]] = []
    tasks: dict[str, int] = {}
    profile = None
    if pid:
        p = session.get(CandidateProfile, pid)
        profile = {"id": str(pid), "full_name": p.full_name} if p else None
        best = list_jobs(session, JobFilters(sort="score", min_score=0.01, limit=5), pid)["items"]
        tasks = {s.value: n for s, n in session.execute(select(JobMatchTask.status, func.count()).where(
            JobMatchTask.candidate_profile_id == pid).group_by(JobMatchTask.status))}
        tasks = {s.value: tasks.get(s.value, 0) for s in MatchTaskStatus}
    return {
        "generated_at": now,
        "jobs": dict(zip(("total", "active", "expired", "new_24h", "new_7d", "duplicates"), jobs, strict=True)),
        "companies": dict(zip(("total", "verified", "pending_review"), companies, strict=True)),
        "sources": source_health(session, now),
        "profile": profile, "matching": tasks, "best_matches": best,
        "recent_runs": _runs(session, 8),
    }


def ats_providers(session: Session) -> list[dict[str, Any]]:
    support = provider_support()
    s = CompanyCareerSource
    usable = and_(s.is_active, s.review_status == ReviewStatus.VERIFIED)
    stats = {pid: rest for pid, *rest in session.execute(
        select(s.ats_provider_id, func.count(), func.count().filter(usable),
               func.count().filter(s.review_status == ReviewStatus.PENDING_REVIEW),
               func.count().filter(usable, s.last_error.is_not(None)),
               func.max(s.last_successful_fetch_at), func.max(s.last_checked_at))
        .where(s.ats_provider_id.is_not(None)).group_by(s.ats_provider_id))}
    jobs = dict(session.execute(
        select(s.ats_provider_id, func.count(Job.id)).join(Job, Job.career_source_id == s.id)
        .where(Job.status == JobStatus.ACTIVE).group_by(s.ats_provider_id)).all())
    out = []
    for p in session.scalars(select(AtsProvider).order_by(AtsProvider.name)):
        total, verified, pending, failing, last_ok, last_checked = stats.get(p.id, (0, 0, 0, 0, None, None))
        out.append({"id": str(p.id), "name": p.name, "key": p.normalized_name,
                    "provider_type": p.provider_type.value, "is_active": p.is_active,
                    "support_level": support.get(p.normalized_name, "not_implemented"),
                    "base_url": p.base_url, "documentation_url": p.documentation_url,
                    "sources_total": total, "sources_verified_active": verified,
                    "sources_pending_review": pending, "sources_failing": failing,
                    "active_jobs": jobs.get(p.id, 0), "last_successful_fetch_at": last_ok,
                    "last_checked_at": last_checked})
    return out


def analytics(session: Session, days: int = 30, profile_id: uuid.UUID | None = None) -> dict[str, Any]:
    now = _now()
    start = (now - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    day = func.date_trunc("day", Job.first_seen_at)
    discovered = dict(session.execute(select(day, func.count()).where(Job.first_seen_at >= start)
                                      .group_by(day)).all())
    hday = func.date_trunc("day", JobSourceHistory.discovered_at)
    expired = dict(session.execute(select(hday, func.count()).where(
        JobSourceHistory.discovered_at >= start, JobSourceHistory.change_type == JobChangeType.EXPIRED)
        .group_by(hday)).all())
    series = []
    for i in range(days):
        d = start + timedelta(days=i)
        series.append({"date": d.date().isoformat(),
                       "discovered": next((n for k, n in discovered.items() if k.date() == d.date()), 0),
                       "expired": next((n for k, n in expired.items() if k.date() == d.date()), 0)})
    active = and_(Job.status == JobStatus.ACTIVE, Job.duplicate_of_job_id.is_(None))

    def breakdown(col, limit: int = 12):
        rows = session.execute(select(col, func.count()).where(active).group_by(col)
                               .order_by(func.count().desc()).limit(limit)).all()
        return [{"label": (k.value if hasattr(k, "value") else k) or "unknown", "count": n} for k, n in rows]

    plabel = func.coalesce(AtsProvider.name, case((CompanyCareerSource.id.is_(None), "Manual / unknown"),
                                                  else_="Career page"))
    by_provider = [{"label": label, "count": n} for label, n in session.execute(
        select(plabel, func.count())
        .select_from(Job).outerjoin(CompanyCareerSource, CompanyCareerSource.id == Job.career_source_id)
        .outerjoin(AtsProvider, AtsProvider.id == CompanyCareerSource.ats_provider_id)
        .where(active).group_by(plabel).order_by(func.count().desc())).all()]
    top_companies = [{"label": name, "count": n} for name, n in session.execute(
        select(Company.name, func.count()).join(Job, Job.company_id == Company.id).where(active)
        .group_by(Company.name).order_by(func.count().desc()).limit(10)).all()]
    pid = active_profile_id(session, profile_id)
    recs: list[dict[str, Any]] = []
    histogram: list[dict[str, Any]] = []
    if pid:
        latest = and_(JobMatchResult.candidate_profile_id == pid, JobMatchResult.is_latest)
        recs = [{"label": r.value, "count": n} for r, n in session.execute(
            select(JobMatchResult.recommendation, func.count()).where(latest)
            .group_by(JobMatchResult.recommendation)).all()]
        bucket = func.least(func.floor(JobMatchResult.overall_score / 10), 9)
        counts = dict(session.execute(select(bucket, func.count()).where(latest).group_by(bucket)).all())
        histogram = [{"label": f"{b * 10}-{b * 10 + 9 if b < 9 else 100}", "count": int(counts.get(b, 0))}
                     for b in range(10)]
    return {"days": days, "series": series, "by_country": breakdown(Job.country),
            "by_remote_type": breakdown(Job.remote_type), "by_employment_type": breakdown(Job.employment_type),
            "by_provider": by_provider, "top_companies": top_companies,
            "match_recommendations": recs, "score_histogram": histogram}
