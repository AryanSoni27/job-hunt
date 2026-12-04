"""Find a company's careers page / ATS board from its public website.

Cautious by design: robots.txt is honoured, every fetch is SSRF-checked, at
most ``max_pages`` pages are requested per company (robots.txt not counted) and
the search stops at the first careers page that loads. No job data is read.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from job_engine.http_client import HttpError, HttpResponse, NotFoundError
from job_engine.services.ats_detection import (
    DetectedBoard,
    career_links,
    detect_board,
    detect_boards_in_html,
    looks_like_careers_page,
)
from job_engine.services.safe_fetch import (
    NotHtmlError,
    RobotsDisallowedError,
    RobotsUnavailableError,
    SafeFetcher,
    UnsafeUrlError,
)
from job_engine.utils.urls import canonical_url, host_matches, host_of


@dataclass
class DetectionOutcome:
    status: str = "not_found"  # ats_found | career_page_found | not_found | skipped | failed
    boards: list[DetectedBoard] = field(default_factory=list)
    career_page: str | None = None
    method: str | None = None  # url_pattern | redirect | homepage_link | careers_page_link | careers_path
    pages_fetched: int = 0
    notes: list[str] = field(default_factory=list)
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status, "method": self.method, "career_page": self.career_page,
            "boards": [b.__dict__ for b in self.boards], "pages_fetched": self.pages_fetched,
            "notes": self.notes[:10], "error": self.error,
        }


class CareerDetector:
    def __init__(self, fetcher: SafeFetcher, *, career_paths: list[str], max_pages: int) -> None:
        self.fetcher = fetcher
        self.career_paths = career_paths
        self.max_pages = max_pages

    def detect(self, *, domain: str | None, careers_url: str | None) -> DetectionOutcome:
        outcome = DetectionOutcome()
        if careers_url and (board := detect_board(careers_url)):
            outcome.status, outcome.method, outcome.boards = "ats_found", "url_pattern", [board]
            return outcome
        if not domain:
            outcome.status, outcome.error = "skipped", "no website domain or ATS careers URL"
            return outcome
        try:
            self._search(domain, careers_url, outcome)
        except RobotsUnavailableError as exc:
            outcome.status, outcome.error = "skipped", str(exc)
        except UnsafeUrlError as exc:
            outcome.status, outcome.error = "skipped", f"unsafe URL: {exc}"
        return outcome

    # ----------------------------------------------------------- internals ---
    def _fetch(self, url: str, outcome: DetectionOutcome) -> HttpResponse | None:
        if outcome.pages_fetched >= self.max_pages:
            return None
        try:
            if not self.fetcher.allowed(url):
                outcome.notes.append(f"robots.txt disallows {url}")
                return None
            outcome.pages_fetched += 1
            return self.fetcher.fetch_html(url)
        except NotFoundError:
            outcome.notes.append(f"404 {url}")
        except RobotsDisallowedError as exc:
            outcome.notes.append(str(exc))
        except NotHtmlError as exc:
            outcome.notes.append(str(exc))
        except HttpError as exc:
            outcome.notes.append(f"{type(exc).__name__} {url}")
            if outcome.error is None:
                outcome.error = f"{type(exc).__name__}: {str(exc)[:200]}"
        return None

    def _found_in(self, response: HttpResponse, method: str, outcome: DetectionOutcome) -> bool:
        if board := detect_board(response.url):  # site redirected to its ATS board
            outcome.status, outcome.method, outcome.boards = "ats_found", "redirect", [board]
            return True
        boards = detect_boards_in_html(response.text, response.url)
        if boards:
            outcome.status, outcome.method, outcome.boards = "ats_found", method, boards
            return True
        return False

    def _search(self, domain: str, careers_url: str | None, outcome: DetectionOutcome) -> None:
        home = f"https://{domain}/"
        candidates: list[str] = []
        if careers_url and canonical_url(careers_url):
            candidates.append(canonical_url(careers_url))  # listed careers page on own site

        homepage = self._fetch(home, outcome)
        if homepage is not None:
            if self._found_in(homepage, "homepage_link", outcome):
                return
            candidates += career_links(homepage.text, homepage.url, domain)[:2]
        candidates += [canonical_url(f"https://{domain}{p}") for p in self.career_paths]

        seen = {canonical_url(home)}
        for url in candidates:
            if not url or url in seen:
                continue
            seen.add(url)
            response = self._fetch(url, outcome)
            if response is None:
                if outcome.pages_fetched >= self.max_pages:
                    outcome.notes.append("page limit reached")
                    break
                continue
            if self._found_in(response, "careers_page_link", outcome):
                return
            final = canonical_url(response.url)
            redirected_back = final in seen and final != url  # e.g. /careers -> homepage
            if redirected_back or not looks_like_careers_page(response.text, response.url):
                outcome.notes.append(f"{url} is not a careers page")
                continue
            # A careers page that loads but embeds no recognisable ATS: custom page.
            outcome.status, outcome.method = "career_page_found", "careers_path"
            outcome.career_page = final
            host = host_of(final)
            if host and not host_matches(host, (domain,)):
                outcome.notes.append(f"careers page is on another domain ({host}); check ownership")
            return
        if outcome.error and outcome.pages_fetched and homepage is None:
            outcome.status = "failed"
