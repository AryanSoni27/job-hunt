"""Recruitee public careers API (read-only).

GET https://{company}.recruitee.com/api/offers/
-> {"offers": [{id, slug, title, description (HTML), requirements (HTML), location,
city, state_name, country, country_code, remote, hybrid, on_site,
employment_type_code (e.g. fulltime_permanent), careers_url, careers_apply_url,
published_at ("YYYY-MM-DD HH:MM:SS UTC"), salary: {min, max, currency, period}, status}]}
robots.txt on {company}.recruitee.com allows all paths (checked 2026-12-04).
"""

from __future__ import annotations

from typing import Any

from job_engine.ats.base import AtsAdapter, require_list, subdomain, text_or_none
from job_engine.models.enums import RemoteType
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.normalization import (
    html_to_text,
    map_employment_type,
    map_salary_period,
    parse_datetime,
    to_decimal,
)


class RecruiteeAdapter(AtsAdapter):
    provider_key = "recruitee"

    def build_url(self, board_identifier: str) -> str:
        return f"https://{subdomain(board_identifier, 'recruitee')}.recruitee.com/api/offers/"

    def extract_postings(self, payload: Any) -> list[dict[str, Any]]:
        return require_list(payload, "offers", "recruitee")

    def parse_posting(self, posting: dict[str, Any]) -> CollectedJob | None:
        if posting.get("status") not in (None, "published"):
            return None
        if posting.get("remote") is True:
            remote_type = RemoteType.REMOTE
        elif posting.get("hybrid") is True:
            remote_type = RemoteType.HYBRID
        elif posting.get("on_site") is True:
            remote_type = RemoteType.ONSITE
        else:
            remote_type = RemoteType.UNKNOWN

        parts = [posting.get("description") or ""]
        if posting.get("requirements"):
            parts.append(f"<h3>Requirements</h3>{posting['requirements']}")
        description_html = "\n".join(p for p in parts if p) or None

        salary = posting.get("salary") if isinstance(posting.get("salary"), dict) else {}
        low, high = to_decimal(salary.get("min")), to_decimal(salary.get("max"))
        currency = (salary.get("currency") or "").upper()
        has_salary = bool((low or high) and len(currency) == 3 and
                          (low is None or high is None or low <= high))
        published = posting.get("published_at") or posting.get("created_at")
        if isinstance(published, str):
            published = published.replace(" UTC", "+00:00")
        url = posting["careers_url"]
        return CollectedJob(
            external_job_id=str(posting["id"]),
            title=posting["title"],
            description_html=description_html,
            description_text=html_to_text(description_html),
            location=text_or_none(posting.get("location")),
            city=text_or_none(posting.get("city")),
            state=text_or_none(posting.get("state_name")),
            country=text_or_none(posting.get("country")),
            remote_type=remote_type,
            employment_type=map_employment_type(posting.get("employment_type_code")),
            salary_min=low if has_salary else None,
            salary_max=high if has_salary else None,
            salary_currency=currency if has_salary else None,
            salary_period=map_salary_period(salary.get("period")) if has_salary else None,
            application_url=posting.get("careers_apply_url") or url,
            source_url=url,
            posted_at=parse_datetime(published),
            raw_data={k: v for k, v in posting.items()
                      if k not in {"description", "requirements", "open_questions", "translations"}},
        )
