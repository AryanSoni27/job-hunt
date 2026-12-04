"""Polite, SSRF-safe page fetching for company websites.

* Only http(s) URLs with public host names; every host (including each redirect
  hop, followed manually) must resolve exclusively to public IP addresses.
* robots.txt is honoured per host: 404 -> everything allowed, 401/403 -> nothing
  allowed, any other failure -> the host is skipped (``RobotsUnavailableError``).
* Rate limiting, retries and the response size cap come from ``HttpClient``.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

from job_engine.http_client import (
    AccessDeniedError,
    HttpClient,
    HttpError,
    HttpResponse,
    NotFoundError,
    safe_url,
)
from job_engine.utils.urls import parse_http_url

ROBOTS_AGENT = "GlobalJobEngine"
Resolver = Callable[[str], list[str]]


class UnsafeUrlError(Exception):
    """URL is not an http(s) URL on a public host (SSRF protection)."""


class RobotsDisallowedError(Exception):
    """robots.txt forbids fetching this URL."""


class RobotsUnavailableError(Exception):
    """robots.txt could not be retrieved, so the host is not crawled."""


class NotHtmlError(Exception):
    """The response is not an HTML document."""


def system_resolver(host: str) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as exc:
        raise UnsafeUrlError(f"cannot resolve {host}: {exc}") from None
    return sorted({info[4][0] for info in infos})


class SafeFetcher:
    def __init__(self, http: HttpClient, *, resolver: Resolver = system_resolver,
                 max_redirects: int = 5, max_page_bytes: int = 3_000_000) -> None:
        self.http = http
        self.resolver = resolver
        self.max_redirects = max_redirects
        self.max_page_bytes = max_page_bytes
        self._robots: dict[str, RobotFileParser | None] = {}
        self._safe_hosts: set[str] = set()
        self.requests_made = 0

    # ------------------------------------------------------------ checks ---
    def check_url(self, url: str) -> str:
        parts = parse_http_url(url)
        if parts is None:
            raise UnsafeUrlError(f"not a public http(s) URL: {safe_url(url)[:200]}")
        host = parts.netloc
        if host not in self._safe_hosts:
            addresses = self.resolver(host)
            if not addresses:
                raise UnsafeUrlError(f"{host} has no addresses")
            for address in addresses:
                ip = ipaddress.ip_address(address.split("%", 1)[0])
                if not ip.is_global:
                    raise UnsafeUrlError(f"{host} resolves to a non-public address")
            self._safe_hosts.add(host)
        return parts.geturl()

    def _get(self, url: str, accept: str) -> HttpResponse:
        """GET following redirects manually so every hop is validated."""
        current = url
        for _ in range(self.max_redirects + 1):
            current = self.check_url(current)
            self.requests_made += 1
            response = self.http.get(current, headers={"Accept": accept}, allow_redirects=False)
            if 300 <= response.status < 400 and response.headers.get("location"):
                current = urljoin(current, response.headers["location"])
                continue
            return HttpResponse(url=current, status=response.status,
                                headers=response.headers, content=response.content)
        raise UnsafeUrlError(f"too many redirects from {safe_url(url)}")

    # ------------------------------------------------------------ robots ---
    def robots_for(self, url: str) -> RobotFileParser:
        parts = parse_http_url(url)
        if parts is None:
            raise UnsafeUrlError(f"not a public http(s) URL: {safe_url(url)[:200]}")
        key = f"{parts.scheme}://{parts.netloc}"
        if key not in self._robots:
            parser: RobotFileParser | None = RobotFileParser()
            try:
                response = self._get(f"{key}/robots.txt", "text/plain, */*")
                parser.parse(response.text.splitlines())
            except NotFoundError:
                parser.allow_all = True
            except AccessDeniedError:
                parser.disallow_all = True
            except (HttpError, UnsafeUrlError):
                parser = None  # unknown rules: do not crawl this host
            self._robots[key] = parser
        parser = self._robots[key]
        if parser is None:
            raise RobotsUnavailableError(f"robots.txt unavailable for {parts.netloc}")
        return parser

    def allowed(self, url: str) -> bool:
        return self.robots_for(url).can_fetch(ROBOTS_AGENT, url)

    # ------------------------------------------------------------- pages ---
    def fetch_html(self, url: str) -> HttpResponse:
        """Fetch an HTML page after robots/SSRF checks. The returned ``url`` is the
        final URL after redirects (also robots-checked)."""
        if not self.allowed(url):
            raise RobotsDisallowedError(f"robots.txt disallows {safe_url(url)}")
        response = self._get(url, "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5")
        if response.url != url and not self.allowed(response.url):
            raise RobotsDisallowedError(f"robots.txt disallows {safe_url(response.url)}")
        content_type = response.headers.get("content-type", "")
        if "html" not in content_type.lower() and not response.content.lstrip()[:15].lower().startswith(
                (b"<!doctype html", b"<html")):
            raise NotHtmlError(f"{safe_url(response.url)} is not HTML ({content_type[:50]})")
        if len(response.content) > self.max_page_bytes:
            raise NotHtmlError(f"{safe_url(response.url)} is larger than {self.max_page_bytes} bytes")
        return response
