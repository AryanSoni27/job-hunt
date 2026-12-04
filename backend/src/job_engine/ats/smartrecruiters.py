"""SmartRecruiters — UNSUPPORTED.

SmartRecruiters' public Posting API lives on api.smartrecruiters.com, whose
robots.txt (checked 2026-12-04) allows only LinkedInBot on /v1/companies/ and
disallows every path for all other user agents. The project rules require
honouring robots.txt, so no requests are made. The jobs.smartrecruiters.com
career pages are JS-rendered views of the same API.

The adapter exists so the provider is reported honestly instead of being
silently ignored; collection runs skip it and previews raise
``UnsupportedProviderError``.
"""

from __future__ import annotations

from typing import Any

from job_engine.ats.base import AtsAdapter, ParseResult, UnsupportedProviderError
from job_engine.http_client import HttpClient
from job_engine.schemas.collected_job import CollectedJob

REASON = ("SmartRecruiters' API host robots.txt disallows automated access for "
          "general user agents; not collected (see docs/ats-integrations.md)")


class SmartRecruitersAdapter(AtsAdapter):
    provider_key = "smartrecruiters"
    support_level = "unsupported"

    def build_url(self, board_identifier: str) -> str:
        raise UnsupportedProviderError(REASON)

    def fetch(self, client: HttpClient, board_identifier: str) -> Any:
        raise UnsupportedProviderError(REASON)

    def extract_postings(self, payload: Any) -> list[dict[str, Any]]:
        raise UnsupportedProviderError(REASON)

    def parse_posting(self, posting: dict[str, Any]) -> CollectedJob | None:
        raise UnsupportedProviderError(REASON)

    def collect(self, client: HttpClient, board_identifier: str) -> ParseResult:
        raise UnsupportedProviderError(REASON)
