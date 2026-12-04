"""Recognise ATS job boards from URLs and HTML (no network, no database).

A board is reported only when the provider *and* board identifier can be read
unambiguously from a URL; anything else is left for review.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, urljoin

from bs4 import BeautifulSoup

from job_engine.ats import get_adapter
from job_engine.ats.base import PayloadError, UnsupportedProviderError
from job_engine.utils.urls import canonical_url, parse_http_url

_BOARD = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}"
_SUB = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# Path segments / sub-domains that are product pages, not tenant boards.
_RESERVED = frozenset({
    "embed", "v0", "v1", "api", "app", "www", "jobs", "j", "assets", "static", "cdn", "help",
    "support", "login", "signup", "auth", "careers-page", "scripts", "widget", "blog",
    "about", "pricing", "privacy", "terms", "en", "de", "fr", "es", "posting-api",
})


@dataclass(frozen=True)
class DetectedBoard:
    provider_key: str
    board_identifier: str
    source_url: str  # canonical public board URL (unique in company_career_sources)
    matched_url: str


def board_url(provider: str, board: str) -> str:
    match provider:
        case "greenhouse":
            return f"https://boards.greenhouse.io/{board}"
        case "lever":
            return f"https://jobs.lever.co/{board}"
        case "ashby":
            return f"https://jobs.ashbyhq.com/{board}"
        case "workable":
            return f"https://apply.workable.com/{board}"
        case "recruitee":
            return f"https://{board}.recruitee.com"
        case "personio":
            host = board if "." in board else f"{board}.jobs.personio.de"
            return f"https://{host}"
        case "teamtailor":
            return f"https://{board}.teamtailor.com/jobs"
        case "workday":
            tenant_dc, site = board.split("/", 1)
            return f"https://{tenant_dc}.myworkdayjobs.com/{site}"
        case "smartrecruiters":
            return f"https://jobs.smartrecruiters.com/{board}"
    raise ValueError(provider)


def _from_host_path(host: str, path: str, query: str) -> tuple[str, str] | None:
    segments = [s for s in path.split("/") if s]
    first = segments[0] if segments else None

    if host in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
        if first == "embed":
            board = (parse_qs(query).get("for") or [None])[0]
            return ("greenhouse", board) if board else None
        return ("greenhouse", first) if first else None
    if host == "boards-api.greenhouse.io" and segments[:2] == ["v1", "boards"] and len(segments) > 2:
        return "greenhouse", segments[2]
    if host == "jobs.lever.co" and first:
        return "lever", first
    if host == "jobs.ashbyhq.com" and first:
        return "ashby", first
    if host == "api.ashbyhq.com" and segments[:2] == ["posting-api", "job-board"] and len(segments) > 2:
        return "ashby", segments[2]
    if host == "apply.workable.com" and first:
        return "workable", first
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") and first:
        return "smartrecruiters", first
    if m := re.fullmatch(rf"({_SUB})\.recruitee\.com", host):
        return "recruitee", m.group(1)
    if m := re.fullmatch(rf"({_SUB})\.jobs\.personio\.(de|com)", host):
        return "personio", m.group(1) if m.group(2) == "de" else host
    if m := re.fullmatch(rf"({_SUB})\.teamtailor\.com", host):
        return "teamtailor", m.group(1)
    if m := re.fullmatch(rf"({_SUB})\.(wd\d{{1,3}})\.myworkdayjobs\.com", host):
        rest = segments[1:] if first and re.fullmatch(r"[a-z]{2}-[A-Za-z]{2}", first) else segments
        if rest and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", rest[0]) and rest[0] not in ("wday",):
            return "workday", f"{m.group(1)}.{m.group(2)}/{rest[0]}"
    return None


def detect_board(url: str | None) -> DetectedBoard | None:
    """Return the board an ATS URL points to, if it can be identified confidently."""
    parts = parse_http_url(url)
    if parts is None:
        return None
    found = _from_host_path(parts.netloc.removeprefix("www."), parts.path, parts.query)
    if not found:
        return None
    provider, board = found
    if provider != "workday" and (not re.fullmatch(_BOARD, board) or board.lower() in _RESERVED):
        return None
    if provider in ("recruitee", "personio", "teamtailor", "workable"):
        board = board.lower()
    adapter = get_adapter(provider)
    if adapter is not None:
        try:
            adapter.build_url(board)  # same validation as collection
        except UnsupportedProviderError:
            pass
        except (PayloadError, ValueError):
            return None
    return DetectedBoard(provider, board, board_url(provider, board), canonical_url(url) or url)


_URL_IN_TEXT = re.compile(r"https?://[^\s\"'<>()\\]+", re.IGNORECASE)
_LINK_ATTRS = (("a", "href"), ("iframe", "src"), ("script", "src"), ("link", "href"),
               ("form", "action"), ("embed", "src"))


def page_urls(html: str, base_url: str) -> list[str]:
    """Absolute URLs referenced by a page (links, frames, scripts and inline text)."""
    soup = BeautifulSoup(html, "html.parser")
    urls: list[str] = []
    for tag, attr in _LINK_ATTRS:
        for element in soup.find_all(tag):
            value = element.get(attr)
            if isinstance(value, str) and value.strip() and not value.startswith(("#", "mailto:", "javascript:")):
                urls.append(urljoin(base_url, value.strip()))
    urls.extend(_URL_IN_TEXT.findall(html))  # embedded widgets configured in JS
    return urls


def detect_boards_in_html(html: str, base_url: str) -> list[DetectedBoard]:
    seen: dict[tuple[str, str], DetectedBoard] = {}
    for url in page_urls(html, base_url):
        board = detect_board(url)
        if board and (board.provider_key, board.board_identifier) not in seen:
            seen[(board.provider_key, board.board_identifier)] = board
    return list(seen.values())


_CAREER_WORDS = re.compile(
    r"\b(careers?|jobs?|join(?:[\s-]+(?:us|the[\s-]+team|our[\s-]+team))|work(?:[\s-]+with|[\s-]+at)[\s-]+us|"
    r"we(?:'|’)?re[\s-]+hiring|open[\s-]+(?:positions|roles)|vacanc(?:y|ies)|opportunities)\b",
    re.IGNORECASE,
)


def career_links(html: str, base_url: str, company_domain: str) -> list[str]:
    """Same-site links whose text or path suggests a careers page, best first."""
    soup = BeautifulSoup(html, "html.parser")
    scored: dict[str, int] = {}
    for anchor in soup.find_all("a"):
        href = anchor.get("href")
        if not isinstance(href, str) or href.startswith(("#", "mailto:", "javascript:")):
            continue
        url = canonical_url(urljoin(base_url, href.strip()), keep_query=False)
        parts = parse_http_url(url)
        if not parts:
            continue
        host = parts.netloc
        if host != company_domain and not host.endswith("." + company_domain):
            continue
        text = " ".join(anchor.get_text(" ").split())[:100]
        score = (2 if _CAREER_WORDS.search(parts.path.replace("-", " ").replace("_", " ")) else 0) + \
                (1 if _CAREER_WORDS.search(text) else 0)
        if score:
            scored[url] = max(score, scored.get(url, 0))
    return sorted(scored, key=lambda u: (-scored[u], len(u)))


def looks_like_careers_page(html: str, url: str) -> bool:
    """The page's own title/headings mention careers/jobs (guards against soft 404s
    and redirects to the homepage)."""
    soup = BeautifulSoup(html, "html.parser")
    texts = [soup.title.get_text(" ") if soup.title else ""]
    texts += [h.get_text(" ") for h in soup.find_all(["h1", "h2"], limit=6)]
    return any(_CAREER_WORDS.search(" ".join(t.split())) for t in texts if t)
