"""Greenhouse Job Board API (public, read-only).

GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true
-> {"jobs": [{id, title, absolute_url, location: {name}, content (entity-encoded
HTML), first_published, updated_at, departments, offices, metadata}], "meta": {...}}
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from job_engine.ats.base import AtsAdapter, require_list, text_or_none
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.normalization import (
    html_to_text,
    parse_datetime,
    remote_type_from_location,
    unescape_html,
)


class GreenhouseAdapter(AtsAdapter):
    provider_key = "greenhouse"

    def build_url(self, board_identifier: str) -> str:
        return (
            "https://boards-api.greenhouse.io/v1/boards/"
            f"{quote(board_identifier, safe='')}/jobs?content=true"
        )

    def extract_postings(self, payload: Any) -> list[dict[str, Any]]:
        return require_list(payload, "jobs", "greenhouse")

    def parse_posting(self, posting: dict[str, Any]) -> CollectedJob | None:
        location = text_or_none((posting.get("location") or {}).get("name"))
        description_html = unescape_html(posting.get("content"))
        url = posting["absolute_url"]
        return CollectedJob(
            external_job_id=str(posting["id"]),
            title=posting["title"],
            description_html=description_html,
            description_text=html_to_text(description_html),
            location=location,
            remote_type=remote_type_from_location(location),
            application_url=url,
            source_url=url,
            posted_at=parse_datetime(posting.get("first_published") or posting.get("updated_at")),
            raw_data={k: v for k, v in posting.items() if k != "content"},
        )
