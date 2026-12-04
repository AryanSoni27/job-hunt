"""Curated public company lists hosted on GitHub (raw Markdown, one request).

``hiring-without-whiteboards`` (https://github.com/poteto/hiring-without-whiteboards,
MIT licence) lists companies with a careers/website link and location:

    - [Acme](https://acme.com/careers) | Pune, India / Remote | Take-home project ...

raw.githubusercontent.com serves no robots.txt (HTTP 404, i.e. no restrictions;
checked 2026-12-04). Entries are *candidates*: the linked page may be a careers
page, an ATS board or the homepage, and every entry starts as pending_review.
"""

from __future__ import annotations

import re

from pydantic import ValidationError

from job_engine.discovery.base import CandidateBatch, CompanyCandidate, DiscoverySourceAdapter
from job_engine.http_client import HttpClient
from job_engine.utils.urls import is_ats_host, normalize_domain

_ENTRY = re.compile(r"^\s*[-*]\s+\[(?P<name>[^\]]{1,200})\]\((?P<url>https?://[^)\s]+)\)\s*\|(?P<rest>.*)$")
_CAREER_PATH = re.compile(r"/(careers?|jobs?|join|work-with-us|hiring|positions|openings)\b", re.I)


class MarkdownCompanyList(DiscoverySourceAdapter):
    """``- [Name](url) | location | notes`` entries (only lines with a ``|`` after
    the link, which skips article/reference links)."""

    def fetch(self, client: HttpClient) -> str:
        return client.get(self.url, headers={"Accept": "text/plain"}).text

    def parse(self, text: str, limit: int) -> CandidateBatch:
        batch = CandidateBatch()
        seen: set[str] = set()
        for line_no, line in enumerate(text.splitlines(), start=1):
            match = _ENTRY.match(line)
            if not match:
                continue
            if len(batch.candidates) >= limit:
                batch.truncated = True
                break
            name, url = match.group("name").strip(), match.group("url").strip()
            location = match.group("rest").split("|", 1)[0].strip() or None
            reference = f"{self.url}#L{line_no}"
            if name.casefold() in seen:
                continue
            seen.add(name.casefold())
            host = normalize_domain(url)
            looks_like_careers = bool(host and (is_ats_host(host) or _CAREER_PATH.search(url)))
            try:
                batch.candidates.append(CompanyCandidate(
                    name=name,
                    # The link is the company's site only when it is not an ATS/careers link;
                    # the domain is still derived from careers links on the company's own host.
                    website_url=None if looks_like_careers else url,
                    careers_url=url if looks_like_careers else None,
                    headquarters_location=location[:255] if location else None,
                    source_reference=reference,
                    raw_data={"line": line.strip()[:1000]},
                ))
            except ValidationError as exc:
                batch.rejected.append({"reference": reference, "reason": str(exc.errors()[0]["msg"])})
        return batch


class HiringWithoutWhiteboards(MarkdownCompanyList):
    key = "hiring-without-whiteboards"
    title = "Hiring Without Whiteboards (GitHub, curated)"
    url = "https://raw.githubusercontent.com/poteto/hiring-without-whiteboards/main/README.md"
    notes = ("Community list of companies with practical interview processes; "
             "global, many remote-friendly. Location text is kept as written.")
