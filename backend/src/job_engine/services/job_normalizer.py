"""Central, deterministic normalization of collected jobs (M8).

Every collector (ATS adapters, career-page crawler) produces ``CollectedJob`` DTOs;
``ingest_jobs`` passes each one through ``normalize_job`` before storing it, so all
sources share the same rules. ``reprocess`` applies the same rules to stored rows.

Principles
* Only what the source states is used. Missing salary, experience, location or
  eligibility is never inferred; ambiguous values are dropped, not guessed.
* Published values stay as published (``title``, ``location``, ``source_url``);
  normalization fills *derived* columns (``normalized_title``, ``city``/``country``,
  ``canonical_url``...) and cleans obviously invalid data.
* Anything dropped or rewritten is noted in ``raw_data["_normalization"]`` with
  the original value, so nothing is lost silently.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from job_engine.models.enums import EmploymentType, RemoteType
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.geo import normalize_country, recognized_country
from job_engine.services.normalization import html_to_text, remote_type_from_location, to_decimal
from job_engine.utils.urls import canonical_url, parse_http_url

MAX_EXPERIENCE_YEARS = Decimal("40")
OLDEST_POSTED = datetime(2000, 1, 1, tzinfo=timezone.utc)

# Indian city spellings (frequent in this project's target market) -> one canonical name.
CITY_ALIASES: dict[str, str] = {
    "bangalore": "Bengaluru", "bengaluru": "Bengaluru", "bombay": "Mumbai", "mumbai": "Mumbai",
    "gurgaon": "Gurugram", "gurugram": "Gurugram", "poona": "Pune", "pune": "Pune",
    "madras": "Chennai", "chennai": "Chennai", "calcutta": "Kolkata", "kolkata": "Kolkata",
    "new delhi": "New Delhi", "delhi": "Delhi", "noida": "Noida", "hyderabad": "Hyderabad",
    "secunderabad": "Secunderabad", "trivandrum": "Thiruvananthapuram",
    "thiruvananthapuram": "Thiruvananthapuram", "cochin": "Kochi", "kochi": "Kochi",
    "mysore": "Mysuru", "mysuru": "Mysuru", "baroda": "Vadodara", "vadodara": "Vadodara",
    "ahmedabad": "Ahmedabad", "jaipur": "Jaipur", "indore": "Indore", "nagpur": "Nagpur",
    "coimbatore": "Coimbatore", "chandigarh": "Chandigarh", "navi mumbai": "Navi Mumbai",
    "thane": "Thane", "bhubaneswar": "Bhubaneswar", "visakhapatnam": "Visakhapatnam",
}
_NON_PLACE = re.compile(r"^(remote|hybrid|anywhere|on-?site|in office|work from home|wfh|"
                        r"multiple locations|various|global|worldwide|flexible)\b", re.IGNORECASE)
_MULTI_LOCATION = re.compile(r"\||;|\bor\b|\band\b|/| & |\n", re.IGNORECASE)

_YEARS = r"(?:years?|yrs?)"
_NUM = r"(\d{1,2}(?:\.\d)?)"
_EXPERIENCE_PATTERNS = (
    re.compile(_NUM + r"\s*(?:-|–|—|to)\s*" + _NUM + r"\s*\+?\s*" + _YEARS, re.IGNORECASE),
    re.compile(_NUM + r"\s*\+\s*" + _YEARS, re.IGNORECASE),
    re.compile(r"(?:minimum|min\.?|at least)\s*(?:of\s*)?" + _NUM + r"\s*\+?\s*" + _YEARS, re.IGNORECASE),
)
_EXPERIENCE_WORD = re.compile(r"experience|exp\.?\b", re.IGNORECASE)

_TITLE_EMPLOYMENT = (
    (re.compile(r"\bintern(ship)?\b", re.IGNORECASE), EmploymentType.INTERNSHIP),
    (re.compile(r"\bpart[\s-]?time\b", re.IGNORECASE), EmploymentType.PART_TIME),
    (re.compile(r"\bcontract(or)?\b|\bfreelance\b", re.IGNORECASE), EmploymentType.CONTRACT),
)
_TITLE_REMOTE = re.compile(r"[(\[\-–|,]\s*(fully\s+)?remote\b|\bremote\s*[)\]]|^remote\b", re.IGNORECASE)
_TITLE_HYBRID = re.compile(r"[(\[\-–|,]\s*hybrid\b|\bhybrid\s*[)\]]", re.IGNORECASE)
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


@dataclass
class NormalizationNotes:
    notes: list[dict[str, Any]] = field(default_factory=list)

    def add(self, field_name: str, action: str, original: Any = None) -> None:
        self.notes.append({"field": field_name, "action": action,
                           "original": original if isinstance(original, (str, int, float, bool))
                           or original is None else str(original)})


# ------------------------------------------------------------------ text ---
def clean_text(value: str | None, *, limit: int | None = None) -> str | None:
    """Collapse whitespace and drop control characters (PostgreSQL rejects NUL)."""
    if value is None:
        return None
    text = " ".join(_CONTROL_CHARS.sub(" ", value).split())
    if limit is not None:
        text = text[:limit]
    return text or None


def clean_multiline(value: str | None) -> str | None:
    if value is None:
        return None
    text = _CONTROL_CHARS.sub(" ", value).strip()
    return text or None


# ------------------------------------------------------------------- URLs ---
def clean_http_url(value: str | None) -> str | None:
    """A public http(s) URL without fragment, or ``None``."""
    if not value:
        return None
    parts = parse_http_url(value.strip())
    return parts._replace(fragment="").geturl() if parts else None


def job_canonical_url(source_url: str | None, application_url: str | None = None) -> str | None:
    """Canonical identity URL of a posting (https, no www/tracking/fragment)."""
    return canonical_url(source_url) or canonical_url(application_url)


# --------------------------------------------------------------- location ---
def normalize_city(value: str | None) -> str | None:
    text = clean_text(value, limit=150)
    if not text:
        return None
    return CITY_ALIASES.get(text.casefold(), text)


def split_location(location: str | None) -> dict[str, str | None]:
    """City/state/country from a single published location such as
    "Pune, Maharashtra, India" — only when its last part is a recognized country.
    Multi-location strings and non-places ("Remote") yield nothing."""
    empty: dict[str, str | None] = {"city": None, "state": None, "country": None}
    if not location or _MULTI_LOCATION.search(location):
        return empty
    parts = [p.strip() for p in location.split(",") if p.strip()]
    if not parts or len(parts) > 3:
        return empty
    country = recognized_country(parts[-1])
    if country is None:
        return empty
    places = [p for p in parts[:-1] if not _NON_PLACE.match(p)]
    if len(places) != len(parts) - 1:  # "Remote, India": country only
        return {**empty, "country": country}
    city = places[0] if places else None
    state = places[1] if len(places) == 2 else None
    return {"city": normalize_city(city), "state": clean_text(state, limit=150), "country": country}


# ------------------------------------------------------------- experience ---
def parse_experience(text: str | None) -> tuple[Decimal | None, Decimal | None] | None:
    """Explicit "3-5 years", "5+ years", "at least 2 years" next to the word
    "experience". Returns ``None`` when absent or when several different
    requirements are stated (ambiguous)."""
    if not text:
        return None
    found: set[tuple[Decimal | None, Decimal | None]] = set()
    sample = text[:50_000]
    for index, pattern in enumerate(_EXPERIENCE_PATTERNS):
        for match in pattern.finditer(sample):
            window = sample[max(0, match.start() - 80): match.end() + 80]
            if not _EXPERIENCE_WORD.search(window):
                continue
            low = Decimal(match.group(1))
            high = Decimal(match.group(2)) if index == 0 else None
            if low > MAX_EXPERIENCE_YEARS or (high is not None and (high > MAX_EXPERIENCE_YEARS or high < low)):
                continue
            found.add((low, high))
    # "3-5 years" also matches nothing else; "5+ years" inside "3-5+ years" is dropped
    ranges = {r for r in found if r[1] is not None}
    singles = {r for r in found if r[1] is None and not any(r[0] in (a, b) for a, b in ranges)}
    candidates = ranges | singles
    return candidates.pop() if len(candidates) == 1 else None


# ------------------------------------------------------------------ main ---
def normalize_job(dto: CollectedJob, *, now: datetime | None = None) -> CollectedJob:
    """Return a normalized copy of ``dto`` (idempotent: normalizing twice is a no-op)."""
    now = now or datetime.now(timezone.utc)
    notes = NormalizationNotes()
    update: dict[str, Any] = {}

    title = clean_text(dto.title, limit=500) or dto.title
    update["title"] = title
    update["location"] = clean_text(dto.location, limit=500)
    update["external_job_id"] = clean_text(dto.external_job_id, limit=255)

    # descriptions: safe plain text always derived from the HTML when missing
    description_html = clean_multiline(dto.description_html)
    description_text = clean_multiline(dto.description_text) or html_to_text(description_html)
    update["description_html"], update["description_text"] = description_html, description_text

    # location parts: stated fields win; a single "City, State, Country" string fills gaps
    split = split_location(update["location"])
    country = normalize_country(dto.country) if dto.country else split["country"]
    if dto.country and country != dto.country:
        notes.add("country", "canonicalized", dto.country)
    update["country"] = country
    update["city"] = normalize_city(dto.city) if dto.city else (
        split["city"] if split["country"] == country else None)
    update["state"] = clean_text(dto.state, limit=150) if dto.state else (
        split["state"] if split["country"] == country else None)

    # remote / hybrid: explicit statements only (source value, then location, then title)
    remote = dto.remote_type
    if remote == RemoteType.UNKNOWN:
        remote = remote_type_from_location(update["location"])
    if remote == RemoteType.UNKNOWN:
        if _TITLE_HYBRID.search(title):
            remote = RemoteType.HYBRID
        elif _TITLE_REMOTE.search(title):
            remote = RemoteType.REMOTE
    update["remote_type"] = remote

    # employment type: explicit title words only when the source gave none
    employment = dto.employment_type
    if employment is None:
        for pattern, value in _TITLE_EMPLOYMENT:
            if pattern.search(title):
                employment = value
                break
    update["employment_type"] = employment

    # experience: stated range kept; else parsed from explicit description text
    low, high = dto.experience_min_years, dto.experience_max_years
    if low is not None and high is not None and low > high:
        notes.add("experience", "dropped: min > max", f"{low}-{high}")
        low = high = None
    if low is None and high is None:
        parsed = parse_experience(description_text)
        if parsed:
            low, high = parsed
    update["experience_min_years"], update["experience_max_years"] = low, high

    # salary: only explicit, consistent values
    s_min, s_max = to_decimal(dto.salary_min), to_decimal(dto.salary_max)
    s_min = s_min if s_min else None  # 0 means "not stated"
    s_max = s_max if s_max else None
    if s_min is not None and s_max is not None and s_min > s_max:
        notes.add("salary", "dropped: min > max", f"{dto.salary_min}-{dto.salary_max}")
        s_min = s_max = None
    currency = dto.salary_currency.upper() if dto.salary_currency else None
    if s_min is None and s_max is None:
        currency, period = None, None
    else:
        period = dto.salary_period
    update.update(salary_min=s_min, salary_max=s_max, salary_currency=currency, salary_period=period)

    # URLs: published source URL kept (identity), cleaned; application URL must be http(s)
    source_url = clean_http_url(dto.source_url) or dto.source_url.strip()
    update["source_url"] = source_url
    application_url = clean_http_url(dto.application_url)
    if dto.application_url and application_url is None:
        notes.add("application_url", "dropped: not a public http(s) URL", dto.application_url[:300])
    update["application_url"] = application_url

    # dates: aware UTC; impossible dates dropped
    posted = dto.posted_at.astimezone(timezone.utc) if dto.posted_at else None
    if posted is not None and (posted > now + timedelta(days=1) or posted < OLDEST_POSTED):
        notes.add("posted_at", "dropped: outside plausible range", posted.isoformat())
        posted = None
    update["posted_at"] = posted

    raw = dict(dto.raw_data) if dto.raw_data else None
    if notes.notes:
        raw = raw or {}
        raw["_normalization"] = notes.notes
    update["raw_data"] = raw
    return dto.model_copy(update=update)
