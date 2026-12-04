"""Deterministic normalization shared by every ingestion path.

Rules: map only what is explicitly stated; unknown stays ``None``/``unknown``.
"""

from __future__ import annotations

import hashlib
import html
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from bs4 import BeautifulSoup

from job_engine.models.enums import EmploymentType, RemoteType, SalaryPeriod

_BLANK_LINES = re.compile(r"\n\s*\n+")
_BLOCK_TAGS = [
    "p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "section",
    "article", "header", "footer", "table", "tr", "blockquote", "pre", "dl", "dt", "dd",
]
_SPACES = re.compile(r"[ \t ]+")


# ------------------------------------------------------------------ text ---
def html_to_text(value: str | None) -> str | None:
    """Safe plain text from (possibly entity-encoded) HTML. Scripts/styles dropped."""
    if not value:
        return None
    raw = value
    if "<" not in raw and "&lt;" in raw:  # entity-encoded HTML (e.g. Greenhouse)
        raw = html.unescape(raw)
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(["script", "style", "noscript", "template", "iframe", "object"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    # Line breaks only around block elements, so inline tags (<b>, <a>) stay in-line.
    for tag in soup.find_all(_BLOCK_TAGS):
        if tag.name == "li":
            tag.insert_before("\n- ")
        else:
            tag.insert_before("\n")
        tag.insert_after("\n")
    text = soup.get_text()
    lines = [_SPACES.sub(" ", line).strip() for line in text.splitlines()]
    text = _BLANK_LINES.sub("\n\n", "\n".join(lines)).strip()
    return text or None


def unescape_html(value: str | None) -> str | None:
    if not value:
        return None
    return html.unescape(value) if "<" not in value and "&lt;" in value else value


# Title variants -> one canonical spelling (whole words only).
_TITLE_WORDS: dict[str, str] = {
    "sr": "senior", "snr": "senior", "jr": "junior", "jnr": "junior", "engg": "engineer",
    "eng": "engineer", "engr": "engineer", "dev": "developer", "mgr": "manager",
    "s/w": "software", "sw": "software", "assoc": "associate", "asst": "assistant",
    "mts": "member of technical staff", "sde": "software development engineer",
    "swe": "software engineer", "back-end": "backend", "back end": "backend",
    "front-end": "frontend", "front end": "frontend", "full-stack": "fullstack",
    "full stack": "fullstack", "i": "1", "ii": "2", "iii": "3", "iv": "4",
}
_TITLE_NOISE = (
    re.compile(r"\((?:[mwfdxhi]\s*/\s*){1,3}[mwfdxhi]\)", re.IGNORECASE),  # (m/w/d), (f/m/x)
    re.compile(r"\b(?:req(?:uisition)?|job)\s*(?:id|#|no\.?)\s*[:#]?\s*[\w-]+", re.IGNORECASE),
    re.compile(r"\[[^\]]{0,40}\]"),  # [Hiring], [R-1234]
)
_TITLE_PUNCT = re.compile(r"[^\w+#/.\s-]")
_TITLE_MULTI = re.compile(r"\b(back|front)[\s-]end\b|\bfull[\s-]stack\b", re.IGNORECASE)


def normalize_title(title: str) -> str:
    """Comparison key for titles: case-folded, gender markers / requisition ids
    removed, common abbreviations expanded (Sr. -> senior, Engg -> engineer...),
    punctuation dropped (keeps C++, C#, .NET). The published title is kept as-is."""
    text = title
    for pattern in _TITLE_NOISE:
        text = pattern.sub(" ", text)
    text = _TITLE_MULTI.sub(lambda m: m.group(0).replace(" ", "").replace("-", ""), text)
    text = _TITLE_PUNCT.sub(" ", text.casefold())
    words = []
    for word in text.split():
        stripped = word.strip(".-/")
        if not stripped:
            continue
        key = stripped if stripped in _TITLE_WORDS else word
        words.append(_TITLE_WORDS.get(key, stripped if word.endswith(".") and stripped.isalpha() else word))
    return " ".join(" ".join(words).split()) or " ".join(title.casefold().split())


# ----------------------------------------------------------- categories ---
_EMPLOYMENT_PATTERNS: tuple[tuple[re.Pattern[str], EmploymentType], ...] = (
    (re.compile(r"\bintern(ship)?\b|\btrainee\b|\bworking student\b"), EmploymentType.INTERNSHIP),
    (re.compile(r"\bpart[\s_-]?time\b"), EmploymentType.PART_TIME),
    (re.compile(r"\bfull[\s_-]?time\b|\bpermanent\b|\bregular\b"), EmploymentType.FULL_TIME),
    (re.compile(r"\bcontract(or)?\b|\bfixed[\s_-]?term\b"), EmploymentType.CONTRACT),
    (re.compile(r"\btemp(orary)?\b|\bseasonal\b"), EmploymentType.TEMPORARY),
    (re.compile(r"\bfreelanc"), EmploymentType.FREELANCE),
)


def map_employment_type(raw: str | None) -> EmploymentType | None:
    """Map a provider's employment label; unrecognized labels stay ``None``."""
    if not raw:
        return None
    # Split CamelCase provider codes: "FullTime" -> "Full Time".
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", raw).casefold().replace("_", " ")
    for pattern, value in _EMPLOYMENT_PATTERNS:
        if pattern.search(text):
            return value
    return None


def map_remote_type(raw: str | None) -> RemoteType:
    if not raw:
        return RemoteType.UNKNOWN
    text = raw.casefold().replace("-", "").replace("_", "").replace(" ", "")
    if "hybrid" in text:
        return RemoteType.HYBRID
    if "remote" in text or text in {"wfh", "workfromhome", "anywhere"}:
        return RemoteType.REMOTE
    if text in {"onsite", "inoffice", "office", "onpremise"}:
        return RemoteType.ONSITE
    return RemoteType.UNKNOWN


def remote_type_from_location(location: str | None) -> RemoteType:
    """Only an explicit 'remote'/'hybrid' in the location text counts."""
    if not location:
        return RemoteType.UNKNOWN
    text = location.casefold()
    if "hybrid" in text:
        return RemoteType.HYBRID
    if re.search(r"\bremote\b|\banywhere\b|\bwork from home\b", text):
        return RemoteType.REMOTE
    return RemoteType.UNKNOWN


_PERIODS = {
    "hour": SalaryPeriod.HOURLY,
    "day": SalaryPeriod.DAILY,
    "week": SalaryPeriod.WEEKLY,
    "month": SalaryPeriod.MONTHLY,
    "year": SalaryPeriod.YEARLY,
    "annual": SalaryPeriod.YEARLY,
}


def map_salary_period(raw: str | None) -> SalaryPeriod | None:
    if not raw:
        return None
    text = raw.casefold()
    for key, value in _PERIODS.items():
        if key in text:
            return value
    return None


def to_decimal(value: object) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number >= 0 else None


# ---------------------------------------------------------------- dates ---
def parse_datetime(value: object) -> datetime | None:
    """ISO-8601 string or epoch milliseconds/seconds -> aware UTC datetime."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            seconds = value / 1000 if value > 10**11 else value
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        if isinstance(value, str):
            text = value.strip().replace("Z", "+00:00")
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None:  # date-only or naive: treat as UTC
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    return None


# ----------------------------------------------------------------- hash ---
def content_hash(
    *,
    title: str,
    description_text: str | None,
    location: str | None,
    employment_type: str | None,
    remote_type: str | None,
) -> str:
    """SHA-256 over the normalized content that defines "the same posting"."""
    parts = [
        normalize_title(title),
        " ".join((description_text or "").split()),
        " ".join((location or "").casefold().split()),
        employment_type or "",
        remote_type or "",
    ]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
