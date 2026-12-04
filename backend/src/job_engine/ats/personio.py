"""Personio public job XML feed (read-only).

GET https://{company}.jobs.personio.de/xml?language=en   (or a *.jobs.personio.com host)
-> <workzag-jobs><position><id/><subcompany/><office/><additionalOffices><office/>...
<department/><name/><jobDescriptions><jobDescription><name/><value/>...</jobDescriptions>
<employmentType/> (permanent|intern|trainee|working_student|freelance|temporary)
<seniority/><schedule/> (full-time|part-time) <yearsOfExperience/> (e.g. "2-5", "lt-1")
<createdAt/><applyUrl/?></position>...</workzag-jobs>
robots.txt on *.jobs.personio.de allows all paths (checked 2026-12-04).

``board_identifier``: the company subdomain (``acme``) or the full host
(``acme.jobs.personio.com``).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from decimal import Decimal
from typing import Any

from job_engine.ats.base import AtsAdapter, hostname_with_suffix, subdomain
from job_engine.ats.xml_feed import child_text, fetch_xml, require_root
from job_engine.http_client import HttpClient
from job_engine.models.enums import EmploymentType
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.normalization import html_to_text, parse_datetime

_TYPE_MAP = {
    "intern": EmploymentType.INTERNSHIP,
    "trainee": EmploymentType.INTERNSHIP,
    "working_student": EmploymentType.INTERNSHIP,
    "freelance": EmploymentType.FREELANCE,
    "temporary": EmploymentType.TEMPORARY,
}
_SCHEDULE_MAP = {"full-time": EmploymentType.FULL_TIME, "part-time": EmploymentType.PART_TIME}
_RANGE = re.compile(r"^(\d{1,2})-(\d{1,2})$")
_LESS_THAN = re.compile(r"^lt-(\d{1,2})$")
_MORE_THAN = re.compile(r"^(?:gt|more-than)-(\d{1,2})$")


def personio_host(identifier: str) -> str:
    if "." in identifier:
        return hostname_with_suffix(identifier, (".jobs.personio.de", ".jobs.personio.com"),
                                    "personio")
    return f"{subdomain(identifier, 'personio')}.jobs.personio.de"


def experience_range(raw: str | None) -> tuple[Decimal | None, Decimal | None]:
    """Only Personio's explicit experience buckets are converted."""
    if not raw:
        return None, None
    text = raw.strip().lower()
    if match := _RANGE.match(text):
        low, high = Decimal(match.group(1)), Decimal(match.group(2))
        return (low, high) if low <= high else (None, None)
    if match := _LESS_THAN.match(text):
        return Decimal(0), Decimal(match.group(1))
    if match := _MORE_THAN.match(text):
        return Decimal(match.group(1)), None
    return None, None


class PersonioAdapter(AtsAdapter):
    provider_key = "personio"

    def build_url(self, board_identifier: str) -> str:
        return f"https://{personio_host(board_identifier)}/xml?language=en"

    def fetch(self, client: HttpClient, board_identifier: str) -> Any:
        root = fetch_xml(client, self.build_url(board_identifier), "personio")
        return {"host": personio_host(board_identifier), "root": root}

    def extract_postings(self, payload: Any) -> list[dict[str, Any]]:
        root = require_root(payload.get("root") if isinstance(payload, dict) else payload,
                            "workzag-jobs", "personio")
        host = payload["host"]
        return [{"host": host, "element": position} for position in root.findall("position")]

    def parse_posting(self, posting: dict[str, Any]) -> CollectedJob | None:
        element: ET.Element = posting["element"]
        job_id = child_text(element, "id")
        title = child_text(element, "name")
        if not job_id or not title:
            raise ValueError("position without id or name")

        sections = []
        for description in element.findall("jobDescriptions/jobDescription"):
            name, value = child_text(description, "name"), child_text(description, "value")
            if value:
                sections.append(f"<h3>{name}</h3>{value}" if name else value)
        description_html = "\n".join(sections) or child_text(element, "jobDescriptionCombined")

        offices = [child_text(element, "office")] + [
            (o.text or "").strip() for o in element.findall("additionalOffices/office")
        ]
        offices = [o for o in offices if o]
        raw_type = (child_text(element, "employmentType") or "").lower()
        schedule = (child_text(element, "schedule") or "").lower()
        employment = _TYPE_MAP.get(raw_type) or _SCHEDULE_MAP.get(schedule)
        exp_min, exp_max = experience_range(child_text(element, "yearsOfExperience"))
        source_url = f"https://{posting['host']}/job/{job_id}"
        return CollectedJob(
            external_job_id=job_id,
            title=title,
            description_html=description_html,
            description_text=html_to_text(description_html),
            location=" / ".join(offices) or None,
            city=offices[0] if len(offices) == 1 else None,
            employment_type=employment,
            experience_min_years=exp_min,
            experience_max_years=exp_max,
            application_url=child_text(element, "applyUrl") or source_url,
            source_url=source_url,
            posted_at=parse_datetime(child_text(element, "createdAt")),
            raw_data={
                child.tag: (child.text or "").strip()
                for child in element
                if child.tag not in {"jobDescriptions", "jobDescriptionCombined", "additionalOffices"}
            } | {"additionalOffices": offices[1:]},
        )
