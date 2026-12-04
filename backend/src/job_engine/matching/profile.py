"""Matching view of a candidate profile and of a job, plus their content hashes (M9).

Only matching-relevant fields enter a hash. Contact details (name, e-mail, phone)
never reach the matcher, the hash or the Claude prompt.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from job_engine.matching.text import fold
from job_engine.services.geo import recognized_country
from job_engine.services.job_normalizer import normalize_city

if TYPE_CHECKING:
    from job_engine.models import CandidateProfile, Job

REMOTE_WORDS = ("remote", "work from home", "wfh")
INTERNATIONAL_WORDS = ("visa sponsorship", "sponsorship", "international", "anywhere", "worldwide",
                       "abroad", "any country")


@dataclass(frozen=True)
class LocationPref:
    """One entry of ``preferred_locations``, in the candidate's order of preference.

    kind: ``city`` (optionally with country), ``country``, ``remote`` (``country``
    None = worldwide) or ``international`` (roles abroad that offer sponsorship).
    """

    kind: str
    raw: str
    rank: int
    city: str | None = None
    country: str | None = None


def parse_location_pref(raw: str, rank: int = 0) -> LocationPref:
    """Parse one preferred-location entry. Raises ``ValueError`` when it is not understood.

    Accepted forms: "Pune, India", "Pune", "India", "Remote", "Remote, India",
    "Remote (worldwide)", "International (visa sponsorship)".
    """
    text = " ".join(raw.split())
    if not text:
        raise ValueError("empty location")
    low = fold(text)
    parts = [p.strip() for p in text.replace("(", ",").replace(")", ",").split(",") if p.strip()]
    countries = [c for c in (recognized_country(p) for p in parts) if c]
    if any(w in low for w in REMOTE_WORDS):
        if len(set(countries)) > 1:
            raise ValueError(f"'{raw}': name one country for a remote preference")
        return LocationPref("remote", text, rank, country=countries[0] if countries else None)
    if any(w in low for w in INTERNATIONAL_WORDS):
        return LocationPref("international", text, rank)
    if len(parts) == 1:
        country = recognized_country(parts[0])
        if country:
            return LocationPref("country", text, rank, country=country)
        return LocationPref("city", text, rank, city=normalize_city(parts[0]) or parts[0])
    country = recognized_country(parts[-1])
    if not country:
        raise ValueError(f"'{raw}': the last part must be a country (e.g. 'Pune, India')")
    return LocationPref("city", text, rank, city=normalize_city(parts[0]) or parts[0], country=country)


@dataclass(frozen=True)
class SkillView:
    name: str  # display name
    key: str  # folded name
    months: int | None
    primary: bool
    proficiency: str | None


@dataclass(frozen=True)
class MatchProfile:
    """Everything the matcher may use about the candidate (no contact details)."""

    id: Any
    experience_years: Decimal | None
    current_title: str | None
    target_titles: tuple[str, ...]
    skills: tuple[SkillView, ...]
    locations: tuple[LocationPref, ...]
    remote_preference: str
    willing_to_relocate: bool
    employment_types: tuple[str, ...]
    min_salary: Decimal | None
    max_salary: Decimal | None
    currency: str | None
    authorized_countries: tuple[str, ...]
    requires_sponsorship: bool | None
    notice_period_days: int | None
    summary: str | None
    invalid_locations: tuple[str, ...] = field(default=())

    @property
    def skill_keys(self) -> set[str]:
        return {s.key for s in self.skills}

    def payload(self) -> dict[str, Any]:
        """Canonical, contact-free representation (hash input and prompt source)."""
        return {
            "experience_years": str(self.experience_years) if self.experience_years is not None else None,
            "current_title": self.current_title,
            "target_titles": list(self.target_titles),
            "skills": [{"name": s.name, "months": s.months, "primary": s.primary,
                        "proficiency": s.proficiency} for s in self.skills],
            "preferred_locations": [p.raw for p in self.locations],
            "remote_preference": self.remote_preference,
            "willing_to_relocate": self.willing_to_relocate,
            "employment_types": list(self.employment_types),
            "salary": {"min": str(self.min_salary) if self.min_salary is not None else None,
                       "max": str(self.max_salary) if self.max_salary is not None else None,
                       "currency": self.currency},
            "work_authorized_countries": list(self.authorized_countries),
            "requires_visa_sponsorship": self.requires_sponsorship,
            "notice_period_days": self.notice_period_days,
            "summary": self.summary,
        }

    @property
    def hash(self) -> str:
        return sha256_json(self.payload())


def sha256_json(value: Any) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def build_match_profile(profile: CandidateProfile) -> MatchProfile:
    locations: list[LocationPref] = []
    invalid: list[str] = []
    for i, raw in enumerate(profile.preferred_locations or []):
        try:
            locations.append(parse_location_pref(raw, i))
        except ValueError:
            invalid.append(raw)
    skills = sorted(
        (SkillView(cs.skill.name, fold(cs.skill.name), cs.experience_months, cs.is_primary,
                   cs.proficiency_level.value if cs.proficiency_level else None)
         for cs in profile.skills),
        key=lambda s: (not s.primary, s.key),
    )
    months = profile.total_experience_months
    return MatchProfile(
        id=profile.id,
        experience_years=(Decimal(months) / 12).quantize(Decimal("0.1")) if months is not None else None,
        current_title=profile.current_job_title,
        target_titles=tuple(profile.preferred_job_titles or ()),
        skills=tuple(skills),
        locations=tuple(locations),
        remote_preference=profile.remote_preference.value,
        willing_to_relocate=bool(profile.willing_to_relocate),
        employment_types=tuple(profile.preferred_employment_types or ()),
        min_salary=profile.preferred_min_salary,
        max_salary=profile.preferred_max_salary,
        currency=profile.currency,
        authorized_countries=tuple(profile.work_authorized_countries or ()),
        requires_sponsorship=profile.requires_visa_sponsorship,
        notice_period_days=profile.notice_period_days,
        summary=profile.profile_summary,
        invalid_locations=tuple(invalid),
    )


def job_text(job: Job) -> str:
    return job.description_text or ""


def job_match_hash(job: Job, company_name: str | None = None) -> str:
    """Hash of everything the matcher reads about a job: a change re-screens it."""
    def s(v: Any) -> Any:
        return None if v is None else (v.value if hasattr(v, "value") else str(v))
    return sha256_json({
        "title": job.title, "company": company_name, "description": job_text(job),
        "location": job.location, "city": job.city, "country": job.country,
        "remote_type": s(job.remote_type), "employment_type": s(job.employment_type),
        "seniority": s(job.seniority_level),
        "experience": [s(job.experience_min_years), s(job.experience_max_years)],
        "salary": [s(job.salary_min), s(job.salary_max), job.salary_currency, s(job.salary_period)],
    })
