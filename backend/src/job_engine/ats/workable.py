"""Workable public jobs widget API (read-only).

GET https://apply.workable.com/api/v1/widget/accounts/{account}?details=true
-> {"name", "description", "jobs": [{title, shortcode, employment_type, telecommuting,
department, url, shortlink, application_url, published_on (YYYY-MM-DD), created_at,
country, city, state, experience, locations: [...], description (HTML)}]}
robots.txt for apply.workable.com allows all paths (checked 2026-12-04).
"""

from __future__ import annotations

from typing import Any

from job_engine.ats.base import AtsAdapter, require_list, subdomain, text_or_none
from job_engine.models.enums import RemoteType
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.normalization import (
    html_to_text,
    map_employment_type,
    parse_datetime,
    remote_type_from_location,
)


class WorkableAdapter(AtsAdapter):
    provider_key = "workable"

    def build_url(self, board_identifier: str) -> str:
        account = subdomain(board_identifier, "workable")
        return f"https://apply.workable.com/api/v1/widget/accounts/{account}?details=true"

    def extract_postings(self, payload: Any) -> list[dict[str, Any]]:
        return require_list(payload, "jobs", "workable")

    def parse_posting(self, posting: dict[str, Any]) -> CollectedJob | None:
        city, state = text_or_none(posting.get("city")), text_or_none(posting.get("state"))
        country = text_or_none(posting.get("country"))
        location = ", ".join(p for p in (city, state, country) if p) or None
        # ``telecommuting: true`` is an explicit remote flag; false is not "onsite".
        remote_type = (RemoteType.REMOTE if posting.get("telecommuting") is True
                       else remote_type_from_location(location))
        description_html = posting.get("description")
        url = posting["url"]
        return CollectedJob(
            external_job_id=str(posting["shortcode"]),
            title=posting["title"],
            description_html=description_html,
            description_text=html_to_text(description_html),
            location=location,
            city=city,
            state=state,
            country=country,
            remote_type=remote_type,
            employment_type=map_employment_type(posting.get("employment_type")),
            application_url=posting.get("application_url") or url,
            source_url=url,
            posted_at=parse_datetime(posting.get("published_on") or posting.get("created_at")),
            raw_data={k: v for k, v in posting.items() if k != "description"},
        )
