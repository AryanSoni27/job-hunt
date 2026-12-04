"""Collect report sheets from PostgreSQL (M11).

Each sheet is a bounded query (``reports.max_rows_per_sheet``); truncation is
reported, never hidden. Values are passed through exactly as stored.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from job_engine.config.settings import Settings
from job_engine.models import (
    AtsProvider,
    CandidateProfile,
    Company,
    CompanyCareerSource,
    Job,
    JobApplication,
    JobDiscoveryRun,
    JobMatchResult,
)
from job_engine.models.enums import JobStatus, MatchRecommendation, ReviewStatus, RunStatus
from job_engine.reporting.excel import Column, SheetData
from job_engine.services import dashboard as dash

JOB_COLUMNS: tuple[Column, ...] = (
    Column("title", "Job title"),
    Column("company", "Company"),
    Column("location", "Location"),
    Column("country", "Country"),
    Column("remote_type", "Remote type"),
    Column("employment_type", "Employment type"),
    Column("experience_min_years", "Exp. min (yrs)", "number"),
    Column("experience_max_years", "Exp. max (yrs)", "number"),
    Column("salary_min", "Salary min", "number"),
    Column("salary_max", "Salary max", "number"),
    Column("salary_currency", "Currency"),
    Column("salary_period", "Salary period"),
    Column("posted_at", "Posted", "datetime"),
    Column("first_seen_at", "First seen", "datetime"),
    Column("application_url", "Application URL", "url"),
    Column("source_url", "Posting URL", "url"),
    Column("source", "Source"),
)
MATCH_COLUMNS: tuple[Column, ...] = (
    Column("score", "Match score", "score"),
    Column("recommendation", "Recommendation"),
)


@dataclass
class ReportData:
    sheets: list[SheetData]
    profile_id: uuid.UUID | None
    profile_name: str | None
    summary: dict[str, Any]


def _flatten(brief: dict[str, Any]) -> dict[str, Any]:
    """dashboard.job_brief -> flat row (no derived or guessed values)."""
    salary = brief.get("salary") or {}
    src = brief["source"]
    match = brief.get("match") or {}
    remote = brief["remote_type"]
    return {
        **{k: brief.get(k) for k in ("title", "location", "country", "employment_type", "experience_min_years",
                                     "experience_max_years", "posted_at", "first_seen_at", "last_seen_at",
                                     "application_url", "source_url", "status")},
        "company": brief["company"]["name"],
        "remote_type": None if remote == "unknown" else remote,
        "salary_min": salary.get("min"), "salary_max": salary.get("max"),
        "salary_currency": salary.get("currency"), "salary_period": salary.get("period"),
        "source": src["provider"] or ("Career page" if src["type"] == "career_page" else None),
        "score": match.get("score"), "recommendation": match.get("recommendation"),
    }


def _jobs(session: Session, f: dash.JobFilters, profile_id: uuid.UUID | None) -> tuple[list[dict[str, Any]], int]:
    page = dash.list_jobs(session, f, profile_id)
    return [_flatten(i) for i in page["items"]], page["total"]


def high_match_threshold(settings: Settings) -> float:
    configured = settings.reports.high_match_min_score
    return configured if configured is not None else float(settings.matching.recommendation.good_match)


def _top_matches(session: Session, profile_id: uuid.UUID, limit: int) -> list[dict[str, Any]]:
    provider = aliased(AtsProvider)
    stmt = (select(JobMatchResult, Job, Company.name, provider.name, CompanyCareerSource.source_type)
            .join(Job, Job.id == JobMatchResult.job_id)
            .join(Company, Company.id == Job.company_id)
            .outerjoin(CompanyCareerSource, CompanyCareerSource.id == Job.career_source_id)
            .outerjoin(provider, provider.id == CompanyCareerSource.ats_provider_id)
            .where(JobMatchResult.candidate_profile_id == profile_id, JobMatchResult.is_latest,
                   JobMatchResult.recommendation != MatchRecommendation.POOR_MATCH,
                   Job.status == JobStatus.ACTIVE, Job.duplicate_of_job_id.is_(None))
            .order_by(JobMatchResult.overall_score.desc(), Job.first_seen_at.desc())
            .limit(limit))
    rows = []
    for m, job, company, prov, stype in session.execute(stmt):
        brief = dash.job_brief(job, company, prov, None, stype, m.overall_score, m.recommendation)
        row = _flatten(brief)
        row["explanation"] = m.explanation
        row["missing_required_skills"] = m.missing_required_skills or None
        row["evaluated_at"] = m.evaluated_at
        rows.append(row)
    return rows


def _companies(session: Session, limit: int) -> tuple[list[dict[str, Any]], int]:
    sources = (select(func.count()).where(CompanyCareerSource.company_id == Company.id)
               .correlate(Company).scalar_subquery())
    active = (select(func.count()).where(Job.company_id == Company.id, Job.status == JobStatus.ACTIVE,
                                         Job.duplicate_of_job_id.is_(None))
              .correlate(Company).scalar_subquery())
    total = session.scalar(select(func.count()).select_from(Company)) or 0
    stmt = (select(Company, sources, active).order_by(active.desc(), Company.name).limit(limit))
    rows = [{"name": c.name, "website": c.website_url, "careers_url": c.careers_url, "country": c.country,
             "industry": c.industry, "review_status": c.review_status, "discovered_via": c.discovery_source,
             "is_active": "yes" if c.is_active else "no", "sources": n_src, "active_jobs": n_jobs,
             "created_at": c.created_at}
            for c, n_src, n_jobs in session.execute(stmt)]
    return rows, total


def _applications(session: Session, profile_id: uuid.UUID | None, limit: int) -> tuple[list[dict[str, Any]], int]:
    base = select(JobApplication, Job, Company.name).join(Job, Job.id == JobApplication.job_id) \
        .join(Company, Company.id == Job.company_id)
    if profile_id:
        base = base.where(JobApplication.candidate_profile_id == profile_id)
    total = session.scalar(select(func.count()).select_from(base.with_only_columns(JobApplication.id).subquery())) or 0
    rows = [{"status": a.application_status, "applied_at": a.applied_at, "follow_up_at": a.follow_up_at,
             "title": j.title, "company": company, "location": j.location, "job_status": j.status,
             "application_url": j.application_url, "source_url": j.source_url, "resume_version": a.resume_version,
             "notes": a.notes, "updated_at": a.updated_at}
            for a, j, company in session.execute(base.order_by(JobApplication.updated_at.desc()).limit(limit))]
    return rows, total


def collect(session: Session, settings: Settings, now: datetime,
            profile_id: uuid.UUID | None = None) -> ReportData:
    cfg = settings.reports
    cap = cfg.max_rows_per_sheet
    pid = dash.active_profile_id(session, profile_id)
    profile = session.get(CandidateProfile, pid) if pid else None
    new_since = now - timedelta(hours=cfg.new_jobs_hours)
    threshold = high_match_threshold(settings)

    top = _top_matches(session, pid, cfg.top_matches_limit) if pid else []
    new_jobs, new_total = _new_jobs(session, pid, now, new_since, cap)
    all_jobs, all_total = _jobs(session, dash.JobFilters(limit=cap, sort="first_seen"), pid)
    closed, closed_total = _closed_jobs(session, pid, now, now - timedelta(days=cfg.closed_jobs_days), cap)
    companies, companies_total = _companies(session, cap)
    applications, apps_total = _applications(session, pid, cap)

    no_profile = "No active candidate profile" if not pid else "No evaluated matches (run match_jobs.py)"
    sheets = [
        SheetData("Top Matches", (*MATCH_COLUMNS, *JOB_COLUMNS, Column("explanation", "Why", "long_text"),
                                  Column("missing_required_skills", "Missing required skills"),
                                  Column("evaluated_at", "Evaluated", "datetime")),
                  top, empty_note=no_profile),
        SheetData("New Jobs", (*MATCH_COLUMNS, *JOB_COLUMNS), new_jobs, truncated_from=new_total,
                  empty_note=f"No jobs first seen in the last {cfg.new_jobs_hours} h"),
        SheetData("All Jobs", (*MATCH_COLUMNS, *JOB_COLUMNS, Column("last_seen_at", "Last seen", "datetime")),
                  all_jobs, truncated_from=all_total, empty_note="No active jobs collected yet"),
        SheetData("Companies", (Column("name", "Company"), Column("website", "Website", "url"),
                                Column("careers_url", "Careers page", "url"), Column("country", "Country"),
                                Column("industry", "Industry"), Column("review_status", "Review status"),
                                Column("discovered_via", "Discovered via"), Column("is_active", "Active"),
                                Column("sources", "Career sources", "integer"),
                                Column("active_jobs", "Active jobs", "integer"),
                                Column("created_at", "Added", "datetime")),
                  companies, truncated_from=companies_total, empty_note="No companies registered"),
        SheetData("Closed Jobs", (Column("status", "Status"), Column("closed_at", "Closed", "datetime"),
                                  *JOB_COLUMNS, Column("last_seen_at", "Last seen", "datetime")),
                  closed, truncated_from=closed_total,
                  empty_note=f"No jobs closed in the last {cfg.closed_jobs_days} days"),
        SheetData("Applications", (Column("status", "Status"), Column("applied_at", "Applied", "datetime"),
                                   Column("follow_up_at", "Follow up", "datetime"), Column("title", "Job title"),
                                   Column("company", "Company"), Column("location", "Location"),
                                   Column("job_status", "Job status"),
                                   Column("application_url", "Application URL", "url"),
                                   Column("source_url", "Posting URL", "url"),
                                   Column("resume_version", "Resume version"), Column("notes", "Notes", "long_text"),
                                   Column("updated_at", "Updated", "datetime")),
                  applications, truncated_from=apps_total, empty_note="No tracked applications"),
    ]
    high = [r for r in top if r["score"] is not None and r["score"] >= threshold]
    summary = {
        "new_jobs": new_total,
        "active_jobs": all_total,
        "closed_jobs": closed_total,
        "companies": companies_total,
        "applications": apps_total,
        "new_jobs_hours": cfg.new_jobs_hours,
        "high_match_threshold": threshold,
        "failures": _failures(session, now),
        "high_matches": _count_high(session, pid, threshold) if pid else 0,
        "top_matches": [{k: r[k] for k in ("title", "company", "location", "country", "remote_type", "score",
                                           "recommendation", "application_url", "source_url")}
                        for r in (high or top)[: cfg.digest_top_matches]],
    }
    return ReportData(sheets, pid, profile.full_name if profile else None, summary)


def _new_jobs(session: Session, pid: uuid.UUID | None, now: datetime, since: datetime,
              cap: int) -> tuple[list[dict[str, Any]], int]:
    f = dash.JobFilters(limit=cap, sort="first_seen")
    stmt = dash.job_query(f, pid, now).where(Job.first_seen_at >= since)
    total = session.scalar(select(func.count()).select_from(stmt.with_only_columns(Job.id).subquery())) or 0
    rows = session.execute(dash.order_jobs(stmt, f).limit(cap)).all()
    return [_flatten(dash.job_brief(*r)) for r in rows], total


def _closed_jobs(session: Session, pid: uuid.UUID | None, now: datetime, since: datetime,
                 cap: int) -> tuple[list[dict[str, Any]], int]:
    f = dash.JobFilters(status="all", limit=cap, include_duplicates=False)
    stmt = dash.job_query(f, pid, now).where(
        Job.status.in_((JobStatus.EXPIRED, JobStatus.CLOSED)),
        func.coalesce(Job.closed_at, Job.updated_at) >= since)
    total = session.scalar(select(func.count()).select_from(stmt.with_only_columns(Job.id).subquery())) or 0
    rows = session.execute(stmt.order_by(func.coalesce(Job.closed_at, Job.updated_at).desc(), Job.id).limit(cap)).all()
    out = []
    for r in rows:
        row = _flatten(dash.job_brief(*r))
        row["closed_at"] = r[0].closed_at
        out.append(row)
    return out, total


def _failures(session: Session, now: datetime, examples: int = 5) -> dict[str, Any]:
    """Verified sources whose last fetch failed, and discovery runs that failed in 24 h."""
    usable = (CompanyCareerSource.is_active, CompanyCareerSource.review_status == ReviewStatus.VERIFIED,
              CompanyCareerSource.last_error.is_not(None))
    failing = session.scalar(select(func.count()).select_from(CompanyCareerSource).where(*usable)) or 0
    sample = session.execute(
        select(Company.name, CompanyCareerSource.last_error).join(Company, Company.id == CompanyCareerSource.company_id)
        .where(*usable).order_by(CompanyCareerSource.last_checked_at.desc().nulls_last()).limit(examples)).all()
    failed_runs = session.scalar(select(func.count()).select_from(JobDiscoveryRun).where(
        JobDiscoveryRun.status == RunStatus.FAILED, JobDiscoveryRun.started_at >= now - timedelta(hours=24))) or 0
    return {"failing_sources": failing, "failed_runs": failed_runs,
            "examples": [{"company": name, "error": (err or "")[:160]} for name, err in sample]}


def _count_high(session: Session, pid: uuid.UUID, threshold: float) -> int:
    return session.scalar(
        select(func.count()).select_from(JobMatchResult).join(Job, Job.id == JobMatchResult.job_id)
        .where(JobMatchResult.candidate_profile_id == pid, JobMatchResult.is_latest,
               JobMatchResult.overall_score >= threshold, Job.status == JobStatus.ACTIVE,
               Job.duplicate_of_job_id.is_(None))) or 0


__all__ = ["JOB_COLUMNS", "ReportData", "collect", "high_match_threshold"]
