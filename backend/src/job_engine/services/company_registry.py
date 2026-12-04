"""Company registry writes: candidate matching/de-duplication, provenance and
career sources. Callers own the transaction (one savepoint per candidate)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from job_engine.discovery.base import CompanyCandidate
from job_engine.models import AtsProvider, Company, CompanyCareerSource, CompanyDiscoveryRecord
from job_engine.models.enums import CareerSourceType, DiscoverySource, ReviewStatus
from job_engine.services.ats_detection import DetectedBoard, detect_board
from job_engine.utils.text import company_match_key, company_name_problem
from job_engine.utils.urls import canonical_url, company_domain, host_of, host_matches

FILLABLE = ("description", "industry", "company_size", "headquarters_location", "country")


@dataclass
class CandidateOutcome:
    reference: str
    name: str
    action: str  # inserted | matched | invalid | conflict | failed
    company_id: str | None = None
    review_status: str | None = None
    reasons: list[str] = field(default_factory=list)
    filled_fields: list[str] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class SourceResult:
    status: str  # created | exists | conflict | invalid
    source_id: str | None = None
    message: str | None = None
    provider: str | None = None
    board_identifier: str | None = None
    source_url: str | None = None
    review_status: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


def provider_id(session: Session, key: str) -> uuid.UUID | None:
    return session.scalar(select(AtsProvider.id).where(AtsProvider.normalized_name == key))


def add_career_source(
    session: Session,
    company: Company,
    *,
    url: str | None = None,
    board: DetectedBoard | None = None,
    method: str,
    review_status: ReviewStatus,
    details: dict[str, Any] | None = None,
) -> SourceResult:
    """Attach an ATS board (``board``) or a custom careers page (``url``).
    Never moves an existing source to a different company."""
    if board is None and url:
        board = detect_board(url)
    if board is not None:
        prov = provider_id(session, board.provider_key)
        if prov is None:
            return SourceResult("invalid", message=f"unknown provider {board.provider_key}")
        existing = session.scalar(select(CompanyCareerSource).where(
            CompanyCareerSource.ats_provider_id == prov,
            CompanyCareerSource.board_identifier == board.board_identifier,
        )) or session.scalar(select(CompanyCareerSource).where(
            CompanyCareerSource.source_url == board.source_url))
        values = dict(source_type=CareerSourceType.ATS_BOARD, ats_provider_id=prov,
                      board_identifier=board.board_identifier, source_url=board.source_url)
        info = dict(provider=board.provider_key, board_identifier=board.board_identifier,
                    source_url=board.source_url)
    else:
        source_url = canonical_url(url)
        if source_url is None:
            return SourceResult("invalid", message="not a valid public http(s) URL")
        existing = session.scalar(select(CompanyCareerSource).where(
            CompanyCareerSource.source_url == source_url))
        values = dict(source_type=CareerSourceType.CAREER_PAGE, source_url=source_url)
        info = dict(source_url=source_url)

    if existing is not None:
        if existing.company_id == company.id:
            return SourceResult("exists", str(existing.id), **info,
                                review_status=existing.review_status.value)
        return SourceResult("conflict", str(existing.id),
                            message="source already belongs to another company", **info)
    source = CompanyCareerSource(company=company, review_status=review_status,
                                 detection_method=method, detection_details=details or {},
                                 is_active=True, **values)
    session.add(source)
    session.flush()
    return SourceResult("created", str(source.id), **info, review_status=review_status.value)


def record_provenance(session: Session, company_id: uuid.UUID, *, discovery_source: DiscoverySource,
                      source_name: str, reference: str, raw_data: dict[str, Any],
                      run_id: uuid.UUID | None) -> None:
    session.execute(
        insert(CompanyDiscoveryRecord)
        .values(id=uuid.uuid4(), company_id=company_id, discovery_run_id=run_id,
                discovery_source=discovery_source.value, source_name=source_name[:100],
                source_reference=reference[:1000], raw_data=raw_data)
        .on_conflict_do_nothing(index_elements=["company_id", "source_name", "source_reference"])
    )


def _website_for(candidate: CompanyCandidate, domain: str | None) -> str | None:
    if not domain:
        return None
    if candidate.website_url and company_domain(candidate.website_url) == domain:
        return canonical_url(candidate.website_url, keep_query=False)
    return f"https://{domain}"  # derived from the company's own careers URL


def _own_careers_url(candidate: CompanyCandidate, domain: str | None) -> str | None:
    """Careers URL worth storing on the company: on its own site or an ATS board."""
    url = candidate.careers_url
    host = host_of(url)
    if not host:
        return None
    if (domain and host_matches(host, (domain,))) or detect_board(url):
        return canonical_url(url)
    return None


def upsert_candidate(
    session: Session,
    candidate: CompanyCandidate,
    *,
    discovery_source: DiscoverySource,
    source_name: str,
    review_status: ReviewStatus,
    run_id: uuid.UUID | None,
) -> CandidateOutcome:
    outcome = CandidateOutcome(candidate.source_reference, candidate.name, "invalid")
    if problem := company_name_problem(candidate.name):
        outcome.reasons.append(problem)
        return outcome

    domain = company_domain(candidate.website_url) or company_domain(candidate.careers_url)
    if candidate.website_url and not company_domain(candidate.website_url):
        outcome.reasons.append("website ignored: not a company-owned public website")
    key = company_match_key(candidate.name)
    name = " ".join(candidate.name.split())

    company = (session.scalar(select(Company).where(Company.website_domain == domain))
               if domain else None)
    notes: str | None = None
    if company is None:
        same_name = session.scalars(select(Company).where(Company.normalized_name == key)).all()
        if domain:
            without_domain = [c for c in same_name if c.website_domain is None]
            if len(same_name) == 1 and without_domain:
                company = without_domain[0]  # name-only record gains its domain
                company.website_domain = domain
                outcome.filled_fields.append("website_domain")
            elif same_name:
                others = ", ".join(f"{c.name} ({c.website_domain or 'no domain'})" for c in same_name)
                notes = f"Possible duplicate: same name as {others}"[:1000]
                outcome.reasons.append("same name as an existing company with another domain")
        elif len(same_name) == 1:
            company = same_name[0]
        elif len(same_name) > 1:
            outcome.action = "conflict"
            outcome.reasons.append("name matches several companies and no domain was given")
            return outcome

    if company is None:
        company = Company(
            name=name, normalized_name=key, website_domain=domain,
            website_url=_website_for(candidate, domain), careers_url=_own_careers_url(candidate, domain),
            discovery_source=discovery_source,
            review_status=ReviewStatus.PENDING_REVIEW if notes else review_status,
            review_notes=notes,
            **{f: getattr(candidate, f) for f in FILLABLE},
        )
        session.add(company)
        session.flush()
        outcome.action = "inserted"
    else:
        outcome.action = "matched"
        conflicts: dict[str, Any] = {}
        updates = {"website_url": _website_for(candidate, domain) if domain else None,
                   "careers_url": _own_careers_url(candidate, domain),
                   **{f: getattr(candidate, f) for f in FILLABLE}}
        for field_name, value in updates.items():
            if value is None:
                continue
            current = getattr(company, field_name)
            if current is None:
                setattr(company, field_name, value)
                outcome.filled_fields.append(field_name)
            elif current != value:
                conflicts[field_name] = value  # never overwrite; keep for review
        if conflicts:
            outcome.reasons.append(f"kept existing values for {', '.join(sorted(conflicts))}")
        session.flush()

    outcome.company_id = str(company.id)
    outcome.review_status = company.review_status.value
    record_provenance(session, company.id, discovery_source=discovery_source,
                      source_name=source_name, reference=candidate.source_reference,
                      raw_data={**candidate.raw_data, "candidate": candidate.model_dump(
                          exclude={"raw_data", "source_reference"}, exclude_none=True)},
                      run_id=run_id)

    if candidate.careers_url:
        board = detect_board(candidate.careers_url)
        own_page = _own_careers_url(candidate, domain) if not board else None
        if board or own_page:
            trusted = board is not None and company.review_status == ReviewStatus.VERIFIED
            result = add_career_source(
                session, company, url=own_page, board=board,
                method="listed_url",
                review_status=ReviewStatus.VERIFIED if trusted else ReviewStatus.PENDING_REVIEW,
                details={"source": source_name, "reference": candidate.source_reference},
            )
            outcome.sources.append(result.as_dict())
    return outcome
