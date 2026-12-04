"""Workday career sites — PARTIAL support (read-only, public CXS JSON endpoints).

List:   POST https://{tenant}.{wdN}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs
        body {"appliedFacets": {}, "limit": 20, "offset": n, "searchText": ""}
        -> {"total", "jobPostings": [{title, externalPath, locationsText, postedOn, bulletFields}]}
Detail: GET  https://{host}/wday/cxs/{tenant}/{site}{externalPath}
        -> {"jobPostingInfo": {id, title, location, additionalLocations, postedOn,
            startDate, timeType, jobReqId, jobDescription (HTML), country{descriptor},
            externalUrl}}
robots.txt on *.myworkdayjobs.com does not disallow these paths (checked 2026-12-04).

Why "partial":
* These endpoints power Workday's own career-site UI; they are public but not a
  documented API and may change without notice.
* Each tenant needs both the data-centre host (``wd1``, ``wd3``, ``wd5``...) and the
  career-site name, which must be discovered manually.
* Descriptions need one request per job, so detail fetches are capped
  (``max_details``); jobs beyond the cap are stored from list data only.
* ``postedOn`` is relative text ("Posted 3 Days Ago"; "30+ Days Ago" -> unknown).

``board_identifier``: ``{tenant}.{wdN}/{site}`` (e.g. ``acme.wd5/External``) or
``{tenant}.{wdN}.myworkdayjobs.com/{site}``.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from job_engine.ats.base import AtsAdapter, ParseResult, PayloadError, require_list, text_or_none
from job_engine.http_client import HttpClient, HttpError
from job_engine.models.enums import EmploymentType
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.normalization import (
    html_to_text,
    map_employment_type,
    remote_type_from_location,
)

_IDENT = re.compile(
    r"^(?P<tenant>[a-z0-9][a-z0-9-]{0,62})\.(?P<dc>wd\d{1,3})(?:\.myworkdayjobs\.com)?"
    r"/(?P<site>[A-Za-z0-9_-]{1,100})$"
)
_DAYS_AGO = re.compile(r"(\d{1,2})\s+days?\s+ago", re.IGNORECASE)
_MULTI_LOCATIONS = re.compile(r"^\d+\s+locations?$", re.IGNORECASE)
_EXTERNAL_PATH = re.compile(r"^/job/[^?#\s]{1,500}$")


def parse_identifier(identifier: str) -> tuple[str, str, str]:
    """Return (host, tenant, site); validated so requests stay on myworkdayjobs.com."""
    value = identifier.strip().rstrip("/").split("://", 1)[-1]
    host_part, _, site_part = value.partition("/")
    match = _IDENT.match(f"{host_part.lower()}/{site_part}")  # site names are case-sensitive
    if not match:
        raise PayloadError(f"workday: invalid board identifier '{identifier[:80]}' "
                           "(expected tenant.wdN/site)")
    tenant, dc, site = match.group("tenant"), match.group("dc"), match.group("site")
    return f"{tenant}.{dc}.myworkdayjobs.com", tenant, site


def posted_from_text(text: str | None, now: datetime) -> datetime | None:
    """Convert Workday's relative "Posted ..." text; vague values stay unknown."""
    if not text:
        return None
    lowered = text.lower()
    if "+" in lowered:  # "30+ Days Ago": actual date unknown
        return None
    day = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    if "today" in lowered:
        return day
    if "yesterday" in lowered:
        return day - timedelta(days=1)
    if match := _DAYS_AGO.search(lowered):
        return day - timedelta(days=int(match.group(1)))
    return None


class WorkdayAdapter(AtsAdapter):
    provider_key = "workday"
    support_level = "partial"
    page_size = 20

    def __init__(self, max_pages: int = 25, max_details: int = 100) -> None:
        self.max_pages = max_pages
        self.max_details = max_details

    def build_url(self, board_identifier: str) -> str:
        host, tenant, site = parse_identifier(board_identifier)
        return f"https://{host}/wday/cxs/{tenant}/{site}/jobs"

    def fetch(self, client: HttpClient, board_identifier: str) -> Any:
        host, tenant, site = parse_identifier(board_identifier)
        list_url = self.build_url(board_identifier)
        postings: list[Any] = []
        total = None
        for page in range(self.max_pages):
            body = {"appliedFacets": {}, "limit": self.page_size,
                    "offset": page * self.page_size, "searchText": ""}
            payload = client.post_json(list_url, body)
            batch = require_list(payload, "jobPostings", "workday")
            if total is None and isinstance(payload.get("total"), int):
                total = payload["total"]
            postings.extend(batch)
            if len(batch) < self.page_size or (total is not None and len(postings) >= total):
                break

        details: dict[str, dict[str, Any]] = {}
        detail_errors = 0
        for posting in postings[: self.max_details]:
            path = posting.get("externalPath") if isinstance(posting, dict) else None
            if not isinstance(path, str) or not _EXTERNAL_PATH.match(path):
                continue
            try:
                info = client.get_json(f"https://{host}/wday/cxs/{tenant}/{site}{path}")
            except HttpError:
                detail_errors += 1  # keep the list-level data for this job
                continue
            if isinstance(info, dict) and isinstance(info.get("jobPostingInfo"), dict):
                details[path] = info["jobPostingInfo"]
        complete = (total is not None and len(postings) >= total) or (
            total is None and len(postings) < self.max_pages * self.page_size)
        return {
            "host": host, "site": site, "postings": postings, "details": details,
            "total": total, "detail_errors": detail_errors, "complete": complete,
            "fetched_at": datetime.now(UTC),
        }

    def parse(self, payload: Any) -> ParseResult:
        result = super().parse(payload)
        result.complete = bool(payload.get("complete", True)) if isinstance(payload, dict) else True
        return result

    def extract_postings(self, payload: Any) -> list[dict[str, Any]]:
        if not isinstance(payload, dict):
            raise PayloadError(f"workday: expected an object, got {type(payload).__name__}")
        postings = require_list(payload, "postings", "workday")
        context = {k: payload.get(k) for k in ("host", "site", "fetched_at")}
        details = payload.get("details") or {}
        return [
            {"listing": p, "detail": details.get(p.get("externalPath")), **context}
            if isinstance(p, dict) else p
            for p in postings
        ]

    def parse_posting(self, posting: dict[str, Any]) -> CollectedJob | None:
        listing: dict[str, Any] = posting["listing"]
        detail: dict[str, Any] = posting.get("detail") or {}
        path = listing["externalPath"]
        if not isinstance(path, str) or not _EXTERNAL_PATH.match(path):
            raise ValueError("posting without a valid externalPath")
        bullets = listing.get("bulletFields") or []
        external_id = (text_or_none(detail.get("jobReqId"))
                       or (text_or_none(bullets[0]) if bullets else None) or path)

        location = text_or_none(detail.get("location")) or text_or_none(listing.get("locationsText"))
        if location and _MULTI_LOCATIONS.match(location):
            location = None  # "3 Locations" is a count, not a place
        extra = [text_or_none(x) for x in detail.get("additionalLocations") or []]
        locations = [loc for loc in [location, *extra] if loc]
        country = detail.get("country") if isinstance(detail.get("country"), dict) else {}

        time_type = text_or_none(detail.get("timeType"))
        employment = map_employment_type(time_type)
        if employment is EmploymentType.OTHER:
            employment = None
        description_html = detail.get("jobDescription")
        source_url = (text_or_none(detail.get("externalUrl"))
                      or f"https://{posting['host']}/{posting['site']}{path}")
        fetched_at = posting.get("fetched_at") or datetime.now(UTC)
        return CollectedJob(
            external_job_id=external_id,
            title=text_or_none(detail.get("title")) or listing["title"],
            description_html=description_html,
            description_text=html_to_text(description_html),
            location=" / ".join(locations) or None,
            country=text_or_none(country.get("descriptor")),
            remote_type=remote_type_from_location(" ".join(locations) or None),
            employment_type=employment,
            application_url=source_url,
            source_url=source_url,
            posted_at=posted_from_text(detail.get("postedOn") or listing.get("postedOn"),
                                       fetched_at),
            raw_data={
                "externalPath": path,
                "bulletFields": bullets,
                "locationsText": listing.get("locationsText"),
                "postedOn": detail.get("postedOn") or listing.get("postedOn"),
                "timeType": time_type,
                "jobReqId": detail.get("jobReqId"),
                "additionalLocations": extra,
                "has_detail": bool(detail),
            },
        )
