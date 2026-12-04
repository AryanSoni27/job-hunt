"""Bounded, polite crawl of one careers page (no database access).

Scope: the start URL's host (``www.`` folded) and, if configured, a path prefix.
Limits: ``max_pages_per_source`` fetches, ``max_depth`` link hops, per-host delay,
page size cap, redirect cap (all from ``CrawlerConfig``). Every URL goes through
``SafeFetcher`` (SSRF + robots.txt). A 401/403/429 or a bot challenge stops the
site immediately with status ``blocked``; nothing is retried around it.
"""

from __future__ import annotations

import logging
import re
from collections import deque
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from job_engine.config.settings import CrawlerConfig
from job_engine.crawler import extract
from job_engine.crawler.render import Renderer
from job_engine.crawler.strategies import PageContext, strategy_for
from job_engine.http_client import (
    AccessDeniedError,
    HttpError,
    RateLimitedError,
    ResponseTooLargeError,
    safe_url,
)
from job_engine.models.enums import CrawlStatus
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.ats_detection import detect_board, detect_boards_in_html
from job_engine.services.safe_fetch import (
    NotHtmlError,
    RobotsDisallowedError,
    RobotsUnavailableError,
    SafeFetcher,
    UnsafeUrlError,
)
from job_engine.utils.urls import canonical_url, parse_http_url

logger = logging.getLogger(__name__)
MAX_ERRORS = 10
_EMBED_HINT = re.compile(r"career|\bjobs?\b|job[-_]?board|openings|vacanc|recruit|hiring", re.IGNORECASE)


@dataclass
class CrawlResult:
    start_url: str
    status: CrawlStatus = CrawlStatus.EMPTY
    jobs: list[CollectedJob] = field(default_factory=list)
    pages_fetched: int = 0
    pages_rendered: int = 0
    pages_failed: int = 0
    skipped: int = 0  # postings that could not be parsed
    duplicates: int = 0
    strategies: dict[str, int] = field(default_factory=dict)
    reason: str | None = None  # why the crawl stopped / failed
    errors: list[str] = field(default_factory=list)
    limit_reached: bool = False
    # ATS boards embedded/linked on crawled pages: better collected by an ATS adapter.
    ats_hints: list[dict[str, str]] = field(default_factory=list)

    pages_unrendered: int = 0  # JS pages that could not be rendered

    @property
    def complete(self) -> bool:
        """Every reachable page was fetched and parsed within the limits: only then
        may absent jobs count towards closing them (M8)."""
        return (self.status == CrawlStatus.SUCCEEDED and not self.limit_reached and self.pages_failed == 0
                and self.pages_unrendered == 0 and self.skipped == 0)

    def note(self, message: str) -> None:
        if len(self.errors) < MAX_ERRORS:
            self.errors.append(message[:300])

    def summary(self) -> dict[str, Any]:
        return {"status": self.status.value, "jobs": len(self.jobs), "pages_fetched": self.pages_fetched,
                "pages_rendered": self.pages_rendered, "pages_failed": self.pages_failed,
                "skipped": self.skipped, "duplicates": self.duplicates, "strategies": self.strategies,
                "reason": self.reason, "errors": self.errors, "limit_reached": self.limit_reached,
                "complete": self.complete,
                "ats_hints": self.ats_hints}


@dataclass
class _Item:
    url: str
    depth: int
    kind: str  # listing | detail
    link_text: str | None = None


class _Stop(Exception):
    def __init__(self, status: CrawlStatus, reason: str) -> None:
        super().__init__(reason)
        self.status, self.reason = status, reason


class CareerCrawler:
    def __init__(self, fetcher: SafeFetcher, config: CrawlerConfig,
                 renderer: Renderer | None = None) -> None:
        self.fetcher = fetcher
        self.config = config
        self.renderer = renderer

    def crawl(self, start_url: str, rules: dict[str, Any] | None = None) -> CrawlResult:
        result = CrawlResult(start_url=start_url)
        try:
            clean_rules = extract.validate_rules(rules or {})
        except ValueError as exc:
            result.status, result.reason = CrawlStatus.FAILED, f"invalid crawl rules: {exc}"
            return result
        parts = parse_http_url(start_url)
        if parts is None:
            result.status, result.reason = CrawlStatus.UNSAFE_URL, "not a public http(s) URL"
            return result
        scope = {parts.netloc.removeprefix("www.")}
        prefix = clean_rules.get("path_prefix")
        js_shell = False
        seen_jobs: set[tuple[str, str]] = set()
        visited: set[str] = set()
        queue: deque[_Item] = deque([_Item(start_url, 0, "listing")])
        try:
            while queue:
                item = queue.popleft()
                key = canonical_url(item.url) or item.url
                if key in visited:
                    continue
                if result.pages_fetched + result.pages_failed >= self.config.max_pages_per_source:
                    result.limit_reached = True
                    break
                visited.add(key)
                page = self._fetch(item, result, first=item.depth == 0)
                if page is None:
                    continue
                final_url, html = page
                soup = extract.parse_html(html)
                if extract.needs_javascript(soup, html):
                    rendered = self._render(final_url, result)
                    if rendered is None:
                        js_shell = True
                        result.pages_unrendered += 1
                        continue
                    html, soup = rendered, extract.parse_html(rendered)
                ctx = PageContext(url=final_url, scope_hosts=scope, kind=item.kind,
                                  link_text=item.link_text, rules=clean_rules)
                if item.kind == "listing":
                    self._ats_hints(html, soup, final_url, scope, result)
                strategy = strategy_for(ctx)
                found = strategy.extract(soup, ctx)
                result.skipped += found.skipped
                for error in found.errors:
                    result.note(error)
                for job in found.jobs:
                    job_key = ("ext", job.external_job_id) if job.external_job_id else ("url", job.source_url)
                    if job_key in seen_jobs:
                        result.duplicates += 1
                        continue
                    seen_jobs.add(job_key)
                    result.jobs.append(job)
                    result.strategies[found.strategy] = result.strategies.get(found.strategy, 0) + 1
                if item.depth >= self.config.max_depth:
                    continue
                known = {j.source_url for j in result.jobs}
                for link in found.detail_links:
                    if (canonical_url(link) or link) not in known and extract.in_scope(link, scope, prefix):
                        queue.append(_Item(link, item.depth + 1, "detail", found.link_texts.get(link)))
                for link in found.next_links:
                    if extract.in_scope(link, scope, prefix):
                        queue.append(_Item(link, item.depth + 1, "listing"))
        except _Stop as stop:
            result.status, result.reason = stop.status, stop.reason
            logger.warning("Crawl of %s stopped: %s", safe_url(start_url), stop.reason)
            return result
        if result.jobs:
            result.status = CrawlStatus.SUCCEEDED
        elif js_shell:
            result.status = CrawlStatus.JS_REQUIRED
            result.reason = result.reason or "page needs JavaScript and could not be rendered"
        elif result.ats_hints and not js_shell and result.pages_fetched > 0:
            result.status = CrawlStatus.EMPTY
            result.reason = "jobs are on an ATS board / embedded widget: " + ", ".join(
                f"{h['provider']}/{h['board']}" for h in result.ats_hints)
        elif result.pages_fetched == 0:
            result.status = CrawlStatus.FAILED
            result.reason = result.reason or "no page could be fetched"
        else:
            result.status = CrawlStatus.EMPTY
        return result

    # ------------------------------------------------------------ helpers ---
    def _fetch(self, item: _Item, result: CrawlResult, *, first: bool) -> tuple[str, str] | None:
        where = safe_url(item.url)
        try:
            self.fetcher.check_url(item.url)  # SSRF first, so a private host is never "robots unavailable"
            response = self.fetcher.fetch_html(item.url)
        except (AccessDeniedError, RateLimitedError) as exc:
            raise _Stop(CrawlStatus.BLOCKED, f"access denied: {exc}") from None
        except RobotsDisallowedError as exc:
            if first:
                raise _Stop(CrawlStatus.ROBOTS_DISALLOWED, str(exc)) from None
            result.note(str(exc))
            result.pages_failed += 1
            return None
        except RobotsUnavailableError as exc:
            raise _Stop(CrawlStatus.ROBOTS_DISALLOWED, str(exc)) from None
        except UnsafeUrlError as exc:
            if first:
                raise _Stop(CrawlStatus.UNSAFE_URL, str(exc)) from None
            result.note(f"unsafe URL skipped: {exc}")
            result.pages_failed += 1
            return None
        except (NotHtmlError, ResponseTooLargeError) as exc:
            result.note(f"{type(exc).__name__}: {exc}")
            result.pages_failed += 1
            if first:
                result.reason = str(exc)
            return None
        except HttpError as exc:
            result.note(f"{type(exc).__name__}: {exc}")
            result.pages_failed += 1
            if first:
                result.reason = f"{type(exc).__name__}: {exc}"
            return None
        result.pages_fetched += 1
        html = response.text
        if marker := extract.detect_challenge(html):
            raise _Stop(CrawlStatus.BLOCKED, f"bot challenge on {where} ({marker})")
        return response.url, html

    @staticmethod
    def _ats_hints(html: str, soup, url: str, scope: set[str], result: CrawlResult) -> None:
        hints = [{"provider": b.provider_key, "board": b.board_identifier}
                 for b in detect_boards_in_html(html, url)[:5]]
        # Careers widgets embedded from another host (unsupported ATS): reported, not crawled.
        for frame in soup.find_all("iframe", src=True)[:20]:
            src = urljoin(url, frame["src"])
            host = (parse_http_url(src).netloc.removeprefix("www.") if parse_http_url(src) else None)
            if host and host not in scope and _EMBED_HINT.search(src) and detect_board(src) is None:
                hints.append({"provider": "embedded", "board": host})
        for anchor in soup.find_all("a", href=True)[:2000]:  # "See current opportunities" -> other host
            href = urljoin(url, anchor["href"])
            parts = parse_http_url(href)
            if parts and parts.netloc.removeprefix("www.") not in scope and                     extract.is_listing_text(anchor.get_text(" ", strip=True)):
                hints.append({"provider": "linked", "board": parts.netloc.removeprefix("www.")})
        for hint in hints:
            if hint not in result.ats_hints:
                result.ats_hints.append(hint)

    def _render(self, url: str, result: CrawlResult) -> str | None:
        if self.renderer is None or not self.config.js_rendering:
            result.note(f"{safe_url(url)} needs JavaScript (rendering disabled/unavailable)")
            return None
        if result.pages_rendered >= self.config.max_rendered_pages_per_source:
            result.note(f"{safe_url(url)} needs JavaScript (render limit reached)")
            return None
        try:
            html = self.renderer.render(url)
        except (AccessDeniedError, RateLimitedError) as exc:
            raise _Stop(CrawlStatus.BLOCKED, f"access denied while rendering: {exc}") from None
        except RobotsDisallowedError as exc:
            result.note(str(exc))
            return None
        except (UnsafeUrlError, HttpError) as exc:
            result.note(f"render failed: {exc}")
            return None
        result.pages_rendered += 1
        if marker := extract.detect_challenge(html):
            raise _Stop(CrawlStatus.BLOCKED, f"bot challenge after rendering {safe_url(url)} ({marker})")
        return html

