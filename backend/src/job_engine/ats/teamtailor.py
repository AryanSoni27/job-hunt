"""Teamtailor public career-site RSS feed (read-only).

GET https://{company}.teamtailor.com/jobs.rss
-> <rss><channel><item><title/><description/> (HTML) <pubDate/> (RFC 822) <link/>
<remoteStatus/> (none|hybrid|temporary|fully) <guid/>
<tt:locations><tt:location><tt:name/><tt:city/><tt:country/>...</tt:location></tt:locations>
<tt:department/>...</item></channel></rss>     (tt = https://teamtailor.com/locations)
robots.txt on *.teamtailor.com allows /jobs (checked 2026-12-04).

The authenticated Teamtailor API (api.teamtailor.com) needs a customer API key
and is intentionally not used. Custom career domains are out of scope here
(register them as career pages for the M7 crawler).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from typing import Any

from job_engine.ats.base import AtsAdapter, subdomain
from job_engine.ats.xml_feed import child_text, fetch_xml, require_root
from job_engine.http_client import HttpClient
from job_engine.models.enums import RemoteType
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.normalization import html_to_text

TT = "{https://teamtailor.com/locations}"
_REMOTE = {
    "fully": RemoteType.REMOTE,
    "hybrid": RemoteType.HYBRID,
    "none": RemoteType.ONSITE,  # Teamtailor's explicit "no remote work"
}


class TeamtailorAdapter(AtsAdapter):
    provider_key = "teamtailor"

    def build_url(self, board_identifier: str) -> str:
        return f"https://{subdomain(board_identifier, 'teamtailor')}.teamtailor.com/jobs.rss"

    def fetch(self, client: HttpClient, board_identifier: str) -> Any:
        return fetch_xml(client, self.build_url(board_identifier), "teamtailor")

    def extract_postings(self, payload: Any) -> list[dict[str, Any]]:
        root = require_root(payload, "rss", "teamtailor")
        return [{"element": item} for item in root.findall("channel/item")]

    def parse_posting(self, posting: dict[str, Any]) -> CollectedJob | None:
        item: ET.Element = posting["element"]
        title, link = child_text(item, "title"), child_text(item, "link")
        if not title or not link:
            raise ValueError("item without title or link")
        locations = item.findall(f"{TT}locations/{TT}location")
        cities = [child_text(loc, f"{TT}city") or child_text(loc, f"{TT}name") for loc in locations]
        countries = {child_text(loc, f"{TT}country") for loc in locations} - {None}
        cities = [c for c in cities if c]
        published = child_text(item, "pubDate")
        try:
            posted_at = parsedate_to_datetime(published) if published else None
        except (TypeError, ValueError):
            posted_at = None
        description_html = child_text(item, "description")
        return CollectedJob(
            external_job_id=child_text(item, "guid") or None,
            title=title,
            description_html=description_html,
            description_text=html_to_text(description_html),
            location=" / ".join(cities) or None,
            city=cities[0] if len(cities) == 1 else None,
            country=next(iter(countries)) if len(countries) == 1 else None,
            remote_type=_REMOTE.get((child_text(item, "remoteStatus") or "").lower(),
                                    RemoteType.UNKNOWN),
            application_url=link,
            source_url=link,
            posted_at=posted_at,
            raw_data={
                "guid": child_text(item, "guid"),
                "remoteStatus": child_text(item, "remoteStatus"),
                "department": child_text(item, f"{TT}department"),
                "role": child_text(item, f"{TT}role"),
                "locations": cities,
                "countries": sorted(countries),
            },
        )
