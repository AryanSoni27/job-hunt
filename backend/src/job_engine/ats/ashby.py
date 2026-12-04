"""Ashby public Job Board API (read-only).

GET https://api.ashbyhq.com/posting-api/job-board/{board_name}?includeCompensation=true
-> {"jobs": [{id, title, location, secondaryLocations, employmentType (FullTime...),
workplaceType (Remote/Hybrid/OnSite), isRemote, isListed, publishedAt, jobUrl,
applyUrl, descriptionHtml, descriptionPlain, address: {postalAddress: {...}},
compensation: {summaryComponents: [{compensationType, interval, currencyCode,
minValue, maxValue}]}}], "apiVersion": "..."}
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from job_engine.ats.base import AtsAdapter, require_list, text_or_none
from job_engine.models.enums import RemoteType
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.normalization import (
    html_to_text,
    map_employment_type,
    map_remote_type,
    map_salary_period,
    parse_datetime,
    to_decimal,
)


class AshbyAdapter(AtsAdapter):
    provider_key = "ashby"

    def build_url(self, board_identifier: str) -> str:
        return (
            "https://api.ashbyhq.com/posting-api/job-board/"
            f"{quote(board_identifier, safe='')}?includeCompensation=true"
        )

    def extract_postings(self, payload: Any) -> list[dict[str, Any]]:
        return require_list(payload, "jobs", "ashby")

    def parse_posting(self, posting: dict[str, Any]) -> CollectedJob | None:
        if posting.get("isListed") is False:
            return None
        remote_type = map_remote_type(posting.get("workplaceType"))
        if remote_type == RemoteType.UNKNOWN and posting.get("isRemote") is True:
            remote_type = RemoteType.REMOTE

        postal = ((posting.get("address") or {}).get("postalAddress")) or {}
        salary = _salary(posting.get("compensation"))
        description_html = posting.get("descriptionHtml")
        description_text = html_to_text(description_html) or text_or_none(
            posting.get("descriptionPlain")
        )
        return CollectedJob(
            external_job_id=str(posting["id"]),
            title=posting["title"],
            description_html=description_html,
            description_text=description_text,
            location=text_or_none(posting.get("location")),
            city=text_or_none(postal.get("addressLocality")),
            state=text_or_none(postal.get("addressRegion")),
            country=text_or_none(postal.get("addressCountry")),
            remote_type=remote_type,
            employment_type=map_employment_type(posting.get("employmentType")),
            application_url=posting.get("applyUrl") or posting.get("jobUrl"),
            source_url=posting["jobUrl"],
            posted_at=parse_datetime(posting.get("publishedAt")),
            raw_data={
                k: v for k, v in posting.items() if k not in {"descriptionHtml", "descriptionPlain"}
            },
            **salary,
        )


def _salary(compensation: Any) -> dict[str, Any]:
    """Use the explicit 'Salary' summary component only (never equity/commission)."""
    if not isinstance(compensation, dict):
        return {}
    for component in compensation.get("summaryComponents") or []:
        if not isinstance(component, dict) or component.get("compensationType") != "Salary":
            continue
        currency = (component.get("currencyCode") or "").upper()
        low, high = to_decimal(component.get("minValue")), to_decimal(component.get("maxValue"))
        if len(currency) != 3 or (low is None and high is None):
            return {}
        if low is not None and high is not None and low > high:
            return {}
        return {
            "salary_min": low,
            "salary_max": high,
            "salary_currency": currency,
            "salary_period": map_salary_period(component.get("interval")),
        }
    return {}
