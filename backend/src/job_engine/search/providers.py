"""Search provider interface and the DDGS (DuckDuckGo) implementation.

The ddgs library is pinned to its ``duckduckgo`` backend, which POSTs to
html.duckduckgo.com (robots.txt there allows all paths, checked 2026-12-04).
``backend="auto"`` is never used because it fans out to other engines.
Rate limits, CAPTCHAs and challenges raise ``SearchBlockedError``: the run stops
and the provider cools down. Nothing tries to get around a block.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup

from job_engine.config.settings import HttpConfig
from job_engine.http_client import (
    AccessDeniedError,
    HttpClient,
    HttpError,
    RateLimitedError,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RawSearchResult:
    rank: int
    url: str
    title: str | None
    snippet: str | None


class SearchProviderError(Exception):
    """Base class for provider failures."""


class SearchBlockedError(SearchProviderError):
    """Rate limited, CAPTCHA or access-denied challenge. Stop; do not retry now."""


class SearchUnavailableError(SearchProviderError):
    """Timeout / network / unexpected provider error (query may be retried later)."""


class SearchProvider(ABC):
    key: ClassVar[str]
    description: ClassVar[str]

    @abstractmethod
    def search(self, query: str, *, region: str, max_results: int) -> list[RawSearchResult]:
        """Return results (possibly empty) or raise a ``SearchProviderError``."""


_BLOCK_HINTS = ("ratelimit", "rate limit", "captcha", "challenge", "anomaly", "403", "429",
                "202 ", "blocked", "forbidden", "too many requests")


class DdgsProvider(SearchProvider):
    key = "ddgs"
    description = "DuckDuckGo HTML results via the ddgs library (duckduckgo backend only)"
    backend = "duckduckgo"

    def __init__(self, *, timeout: float = 15, factory: Callable[[], Any] | None = None) -> None:
        self._timeout = timeout
        self._factory = factory

    def _client(self) -> Any:
        if self._factory is not None:
            return self._factory()
        from ddgs import DDGS  # imported lazily: optional at test time

        return DDGS(timeout=int(self._timeout))

    def search(self, query: str, *, region: str, max_results: int) -> list[RawSearchResult]:
        try:
            from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException
        except ImportError as exc:  # pragma: no cover - dependency missing
            raise SearchUnavailableError(f"ddgs is not installed: {exc}") from None
        try:
            raw = self._client().text(query, region=region, safesearch="moderate",
                                      max_results=max_results, backend=self.backend)
        except RatelimitException as exc:
            raise SearchBlockedError(f"rate limited: {exc}") from None
        except TimeoutException as exc:
            raise SearchUnavailableError(f"timeout: {exc}") from None
        except DDGSException as exc:
            message = str(exc)
            lowered = message.casefold()
            if "no results" in lowered:
                return []
            if any(hint in lowered for hint in _BLOCK_HINTS):
                raise SearchBlockedError(message[:300]) from None
            raise SearchUnavailableError(message[:300]) from None
        results = []
        for index, item in enumerate(raw or [], start=1):
            if isinstance(item, dict) and isinstance(item.get("href"), str):
                results.append(RawSearchResult(index, item["href"], item.get("title"), item.get("body")))
        return results


class DuckDuckGoHtmlProvider(SearchProvider):
    """The same public endpoint the ddgs ``duckduckgo`` backend uses
    (POST https://html.duckduckgo.com/html/), fetched with the project's own HTTP
    client. Used where ddgs cannot load (e.g. its native ``primp`` module is
    blocked by Windows Application Control). No retries: any 202/403/429 or
    challenge page raises ``SearchBlockedError``."""

    key = "duckduckgo_html"
    description = "DuckDuckGo HTML endpoint via requests (fallback for ddgs)"
    url = "https://html.duckduckgo.com/html/"

    def __init__(self, client: HttpClient) -> None:
        self.client = client

    def search(self, query: str, *, region: str, max_results: int) -> list[RawSearchResult]:
        try:
            response = self.client.request("POST", self.url, form_body={"q": query, "kl": region},
                                           headers={"Accept": "text/html",
                                                    "Referer": "https://html.duckduckgo.com/"})
        except (RateLimitedError, AccessDeniedError) as exc:
            raise SearchBlockedError(str(exc)[:300]) from None
        except HttpError as exc:
            raise SearchUnavailableError(f"{type(exc).__name__}: {str(exc)[:300]}") from None
        if response.status == 202:  # DuckDuckGo's "anomaly" (bot) answer
            raise SearchBlockedError("HTTP 202 anomaly response")
        return parse_duckduckgo_html(response.text, max_results)


_CHALLENGE_MARKERS = ("anomaly-modal", "challenge-form")  # always a bot challenge
_SOFT_MARKERS = ("captcha", "bots use duckduckgo too", "unusual traffic")  # only without results


def parse_duckduckgo_html(html: str, max_results: int) -> list[RawSearchResult]:
    lowered = html.casefold()
    if any(marker in lowered for marker in _CHALLENGE_MARKERS):
        raise SearchBlockedError("challenge page returned (not bypassed)")
    results = _parse_results(html, max_results)
    if not results and any(marker in lowered for marker in _SOFT_MARKERS):
        raise SearchBlockedError("challenge page returned (not bypassed)")
    return results


def _parse_results(html: str, max_results: int) -> list[RawSearchResult]:
    soup = BeautifulSoup(html, "html.parser")
    results: list[RawSearchResult] = []
    for block in soup.select("div.result"):
        classes = block.get("class") or []
        if "result--ad" in classes:
            continue
        link = block.select_one("a.result__a")
        if link is None or not link.get("href"):
            continue
        href = link["href"]
        if href.startswith("//"):
            href = "https:" + href
        parts = urlsplit(href)
        if parts.netloc.endswith("duckduckgo.com") and parts.path.startswith("/l/"):
            href = (parse_qs(parts.query).get("uddg") or [""])[0]  # redirect wrapper
        if not href.startswith(("http://", "https://")) or "duckduckgo.com/y.js" in href:
            continue
        snippet = block.select_one(".result__snippet")
        results.append(RawSearchResult(
            rank=len(results) + 1, url=href,
            title=" ".join(link.get_text(" ").split()) or None,
            snippet=" ".join(snippet.get_text(" ").split()) if snippet else None))
        if len(results) >= max_results:
            break
    return results


def ddgs_available() -> tuple[bool, str | None]:
    try:
        from ddgs import DDGS

        DDGS()  # loads the native HTTP backend
    except Exception as exc:  # ImportError / DLL blocked by OS policy
        return False, f"{type(exc).__name__}: {str(exc)[:200]}"
    return True, None


def build_providers(enabled: list[str], *, timeout: float,
                    http: HttpConfig | None = None) -> dict[str, SearchProvider]:
    """Enabled providers that can actually run here (unavailable ones are logged)."""
    providers: dict[str, SearchProvider] = {}
    for key in enabled:
        if key == "ddgs":
            ok, reason = ddgs_available()
            if ok:
                providers[key] = DdgsProvider(timeout=timeout)
            else:
                logger.warning("Search provider ddgs unavailable: %s", reason)
        elif key == "duckduckgo_html":
            base = http or HttpConfig()
            client = HttpClient(base.model_copy(update={"max_retries": 0, "timeout_seconds": timeout}))
            providers[key] = DuckDuckGoHtmlProvider(client)
        else:
            logger.warning("Unknown search provider %s ignored", key)
    return providers
