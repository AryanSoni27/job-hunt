"""Lever Postings API (public, read-only).

GET https://api.lever.co/v0/postings/{site}?mode=json
-> [{id, text, hostedUrl, applyUrl, createdAt (epoch ms), country (ISO-2),
workplaceType, categories: {commitment, location, team, allLocations},
description, lists: [{text, content}], additional, salaryRange?}]
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from job_engine.ats.base import AtsAdapter, require_list, text_or_none
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.geo import country_from_code
from job_engine.services.normalization import (
    html_to_text,
    map_employment_type,
    map_remote_type,
    map_salary_period,
    parse_datetime,
    remote_type_from_location,
    to_decimal,
)
from job_engine.models.enums import RemoteType


class LeverAdapter(AtsAdapter):
    provider_key = "lever"

    def build_url(self, board_identifier: str) -> str:
        return f"https://api.lever.co/v0/postings/{quote(board_identifier, safe='')}?mode=json"

    def extract_postings(self, payload: Any) -> list[dict[str, Any]]:
        return require_list(payload, None, "lever")

    def parse_posting(self, posting: dict[str, Any]) -> CollectedJob | None:
        categories = posting.get("categories") or {}
        location = text_or_none(categories.get("location"))
        remote_type = map_remote_type(posting.get("workplaceType"))
        if remote_type == RemoteType.UNKNOWN:
            remote_type = remote_type_from_location(location)

        sections = [posting.get("description") or ""]
        for item in posting.get("lists") or []:
            if isinstance(item, dict):
                sections.append(f"<h3>{item.get('text') or ''}</h3><ul>{item.get('content') or ''}</ul>")
        sections.append(posting.get("additional") or "")
        description_html = "\n".join(s for s in sections if s) or None

        salary = posting.get("salaryRange") or {}
        salary_min, salary_max = to_decimal(salary.get("min")), to_decimal(salary.get("max"))
        currency = (salary.get("currency") or "").upper() or None
        has_salary = (salary_min or salary_max) and currency and len(currency) == 3

        return CollectedJob(
            external_job_id=str(posting["id"]),
            title=posting["text"],
            description_html=description_html,
            description_text=html_to_text(description_html),
            location=location,
            country=country_from_code(posting.get("country")),
            remote_type=remote_type,
            employment_type=map_employment_type(categories.get("commitment")),
            salary_min=salary_min if has_salary else None,
            salary_max=salary_max if has_salary else None,
            salary_currency=currency if has_salary else None,
            salary_period=map_salary_period(salary.get("interval")) if has_salary else None,
            application_url=posting.get("applyUrl") or posting.get("hostedUrl"),
            source_url=posting["hostedUrl"],
            posted_at=parse_datetime(posting.get("createdAt")),
            raw_data={
                k: v
                for k, v in posting.items()
                if k not in {"description", "descriptionPlain", "lists", "additional",
                             "additionalPlain", "descriptionBody", "descriptionBodyPlain",
                             "opening", "openingPlain"}
            },
        )
