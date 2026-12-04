"""Polite, bounded HTTP client shared by every collector.

- identifiable User-Agent, per-request timeout
- per-host minimum delay (rate limiting)
- bounded retries with exponential backoff for 429 / 5xx / network errors only
  (honours ``Retry-After`` up to ``max_backoff_seconds``)
- response size cap (streamed; never buffers more than the limit)
- errors classified into a small exception hierarchy

URLs may carry tokens in query strings, so only scheme+host+path is logged.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import requests

from job_engine.config.settings import HttpConfig

logger = logging.getLogger(__name__)


class HttpError(Exception):
    """Base class. ``retryable`` tells callers whether trying later may help."""

    retryable = False

    def __init__(self, message: str, *, url: str = "", status: int | None = None) -> None:
        super().__init__(message)
        self.url = url
        self.status = status


class NotFoundError(HttpError):
    """404/410: the board/page does not exist (anymore)."""


class AccessDeniedError(HttpError):
    """401/403 or a bot challenge: never bypassed."""


class ClientRequestError(HttpError):
    """Other 4xx."""


class RateLimitedError(HttpError):
    retryable = True


class ServerError(HttpError):
    retryable = True


class NetworkError(HttpError):
    retryable = True


class ResponseTooLargeError(HttpError):
    pass


class InvalidResponseError(HttpError):
    """Body is not what was expected (e.g. malformed JSON)."""


def safe_url(url: str) -> str:
    """URL without query string/fragment, for logs."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


@dataclass(frozen=True)
class HttpResponse:
    url: str
    status: int
    headers: dict[str, str]
    content: bytes

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        try:
            return json.loads(self.content)
        except ValueError as exc:
            raise InvalidResponseError(
                f"Malformed JSON from {safe_url(self.url)}: {exc}", url=self.url, status=self.status
            ) from None


class HttpClient:
    def __init__(
        self,
        config: HttpConfig,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": config.user_agent})
        self._sleep = sleep
        self._clock = clock
        self._last_request: dict[str, float] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------ public ---
    def get(self, url: str, *, headers: dict[str, str] | None = None,
            allow_redirects: bool = True) -> HttpResponse:
        return self.request("GET", url, headers=headers, allow_redirects=allow_redirects)

    def post_json(self, url: str, body: Any, *, headers: dict[str, str] | None = None) -> Any:
        """POST a JSON body to a public read endpoint (e.g. a search API) and decode JSON."""
        merged = {"Accept": "application/json", **(headers or {})}
        return self.request("POST", url, headers=merged, json_body=body).json()

    def request(self, method: str, url: str, *, headers: dict[str, str] | None = None,
                allow_redirects: bool = True, json_body: Any = None,
                form_body: dict[str, str] | None = None) -> HttpResponse:
        attempt = 0
        while True:
            try:
                return self._send(method, url, headers=headers, allow_redirects=allow_redirects,
                                  json_body=json_body, form_body=form_body)
            except HttpError as exc:
                if not exc.retryable or attempt >= self.config.max_retries:
                    raise
                delay = self._backoff(attempt, exc)
                logger.warning(
                    "Retrying %s after %s (attempt %d/%d, waiting %.1fs)",
                    safe_url(url), type(exc).__name__, attempt + 1, self.config.max_retries, delay,
                )
                self._sleep(delay)
                attempt += 1

    def get_json(self, url: str, *, headers: dict[str, str] | None = None) -> Any:
        merged = {"Accept": "application/json", **(headers or {})}
        return self.get(url, headers=merged).json()

    def close(self) -> None:
        self.session.close()

    # ----------------------------------------------------------- helpers ---
    def _throttle(self, url: str) -> None:
        host = urlsplit(url).netloc.lower()
        with self._lock:
            last = self._last_request.get(host)
            now = self._clock()
            if last is not None:
                wait = self.config.per_host_delay_seconds - (now - last)
                if wait > 0:
                    self._sleep(wait)
            self._last_request[host] = self._clock()

    def _backoff(self, attempt: int, exc: HttpError) -> float:
        delay = self.config.backoff_seconds * (2**attempt)
        retry_after = getattr(exc, "retry_after", None)
        if retry_after is not None:
            delay = max(delay, retry_after)
        return min(delay, self.config.max_backoff_seconds)

    def _send(self, method: str, url: str, *, headers: dict[str, str] | None,
              allow_redirects: bool, json_body: Any = None,
              form_body: dict[str, str] | None = None) -> HttpResponse:
        self._throttle(url)
        try:
            response = self.session.request(
                method,
                url,
                headers=headers,
                json=json_body,
                data=form_body,
                timeout=self.config.timeout_seconds,
                stream=True,
                allow_redirects=allow_redirects,
            )
        except requests.Timeout:
            raise NetworkError(f"Timeout fetching {safe_url(url)}", url=url) from None
        except requests.RequestException as exc:
            raise NetworkError(
                f"Network error fetching {safe_url(url)}: {type(exc).__name__}", url=url
            ) from None

        try:
            self._raise_for_status(url, response)
            content = self._read_capped(url, response)
        finally:
            response.close()
        return HttpResponse(
            url=response.url or url,
            status=response.status_code,
            headers={k.lower(): v for k, v in response.headers.items()},
            content=content,
        )

    def _raise_for_status(self, url: str, response: requests.Response) -> None:
        status = response.status_code
        if status < 400:
            return
        where = safe_url(url)
        if status in (404, 410):
            raise NotFoundError(f"{status} Not Found: {where}", url=url, status=status)
        if status in (401, 403):
            raise AccessDeniedError(f"{status} Access denied: {where}", url=url, status=status)
        if status == 429:
            error = RateLimitedError(f"429 Rate limited: {where}", url=url, status=status)
            error.retry_after = _parse_retry_after(response.headers.get("Retry-After"))  # type: ignore[attr-defined]
            raise error
        if status >= 500:
            raise ServerError(f"{status} Server error: {where}", url=url, status=status)
        raise ClientRequestError(f"{status} Client error: {where}", url=url, status=status)

    def _read_capped(self, url: str, response: requests.Response) -> bytes:
        limit = self.config.max_response_bytes
        declared = response.headers.get("Content-Length")
        if declared and declared.isdigit() and int(declared) > limit:
            raise ResponseTooLargeError(
                f"Response from {safe_url(url)} declares {declared} bytes (limit {limit})", url=url
            )
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=65536):
            total += len(chunk)
            if total > limit:
                raise ResponseTooLargeError(
                    f"Response from {safe_url(url)} exceeded {limit} bytes", url=url
                )
            chunks.append(chunk)
        return b"".join(chunks)


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    if value.strip().isdigit():
        return float(value.strip())
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - time.time())
