"""Optional JavaScript rendering with Playwright (headless Chromium).

Used only for pages the static fetch identified as empty JavaScript shells, after
the page URL itself passed robots.txt and SSRF checks. Inside the browser:

* every request (document, XHR, script...) is checked against the SSRF rules
  (public http(s) hosts only); others are aborted;
* images, media and fonts are not loaded; downloads are refused;
* 401/403/429 on the document, or a bot challenge, -> ``AccessDeniedError``
  (never bypassed); the HTML size is capped.

The page runs its own scripts as in any normal browser visit; nothing else is executed.
"""

from __future__ import annotations

import logging
from typing import Protocol

from job_engine.http_client import AccessDeniedError, HttpError, RateLimitedError, safe_url
from job_engine.services.safe_fetch import RobotsDisallowedError, SafeFetcher, UnsafeUrlError

logger = logging.getLogger(__name__)

_SKIPPED_RESOURCES = {"image", "media", "font"}


class Renderer(Protocol):
    def render(self, url: str) -> str: ...

    def close(self) -> None: ...


class RenderError(HttpError):
    """Rendering failed (browser missing, timeout, navigation error)."""


def playwright_available() -> bool:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return False
    return True


class PlaywrightRenderer:
    def __init__(self, fetcher: SafeFetcher, *, user_agent: str, timeout_seconds: float,
                 max_bytes: int) -> None:
        self.fetcher = fetcher
        self.user_agent = user_agent
        self.timeout_ms = int(timeout_seconds * 1000)
        self.max_bytes = max_bytes
        self._playwright = None
        self._browser = None

    def _ensure_browser(self):
        if self._browser is None:
            try:
                from playwright.sync_api import sync_playwright
            except ImportError:
                raise RenderError("Playwright is not installed") from None
            try:
                self._playwright = sync_playwright().start()
                self._browser = self._playwright.chromium.launch(headless=True)
            except Exception as exc:
                self.close()
                raise RenderError(f"Cannot start headless Chromium: {str(exc)[:200]}") from None
        return self._browser

    def _allowed(self, url: str) -> bool:
        try:
            self.fetcher.check_url(url)
        except UnsafeUrlError:
            return False
        return True

    def render(self, url: str) -> str:
        self.fetcher.check_url(url)
        browser = self._ensure_browser()
        context = browser.new_context(user_agent=self.user_agent, accept_downloads=False,
                                      service_workers="block", java_script_enabled=True)
        try:
            page = context.new_page()

            def route(route_obj, request) -> None:
                if request.resource_type in _SKIPPED_RESOURCES or not self._allowed(request.url):
                    route_obj.abort()
                else:
                    route_obj.continue_()

            page.route("**/*", route)
            try:
                response = page.goto(url, wait_until="networkidle", timeout=self.timeout_ms)
            except Exception as exc:
                raise RenderError(f"Rendering {safe_url(url)} failed: {str(exc).splitlines()[0][:200]}",
                                  url=url) from None
            status = response.status if response is not None else None
            if status in (401, 403):
                raise AccessDeniedError(f"{status} Access denied (rendered): {safe_url(url)}",
                                        url=url, status=status)
            if status == 429:
                raise RateLimitedError(f"429 Rate limited (rendered): {safe_url(url)}", url=url, status=429)
            if status is not None and status >= 400:
                raise RenderError(f"{status} while rendering {safe_url(url)}", url=url, status=status)
            if not self._allowed(page.url):
                raise UnsafeUrlError(f"rendered page ended on a non-public URL: {safe_url(page.url)}")
            if page.url.split("#", 1)[0] != url and not self.fetcher.allowed(page.url):
                raise RobotsDisallowedError(f"robots.txt disallows {safe_url(page.url)}")
            html = page.content()
        finally:
            context.close()
        if len(html.encode("utf-8", "ignore")) > self.max_bytes:
            raise RenderError(f"Rendered {safe_url(url)} exceeds {self.max_bytes} bytes", url=url)
        return html

    def close(self) -> None:
        for closer in (getattr(self._browser, "close", None), getattr(self._playwright, "stop", None)):
            if closer is not None:
                try:
                    closer()
                except Exception:  # pragma: no cover - best effort shutdown
                    logger.debug("Playwright shutdown error", exc_info=True)
        self._browser = self._playwright = None
