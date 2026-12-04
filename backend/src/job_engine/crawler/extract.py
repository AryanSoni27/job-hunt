"""Pure HTML -> data extraction for custom careers pages (no network, no DB).

Strategies, most reliable first:

1. **JSON-LD** ``schema.org/JobPosting`` (incl. ``@graph`` and ``ItemList``): the
   structured data Google for Jobs requires, so many career sites publish it.
2. **Per-site CSS rules** (``company_career_sources.crawl_rules``), when configured.
3. **Generic HTML**, deliberately conservative: a listing page only yields *links*
   to postings (same host, posting-shaped path, job-title-like anchor text); a
   detail page only yields a job when it has an ``<h1>`` title and was reached from
   such a link. Nothing is guessed: unknown fields stay empty.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag
from pydantic import ValidationError

from job_engine.models.enums import EmploymentType, RemoteType
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.geo import country_from_code
from job_engine.services.normalization import (
    html_to_text,
    map_employment_type,
    map_salary_period,
    parse_datetime,
    remote_type_from_location,
    to_decimal,
)
from job_engine.utils.urls import canonical_url, parse_http_url

MAX_JSONLD_BLOCKS = 50
MAX_JSONLD_NODES = 2000
MAX_DESCRIPTION_CHARS = 200_000

# Links that are files, not pages: never followed or downloaded.
FILE_EXTENSIONS = re.compile(
    r"\.(pdf|docx?|xlsx?|pptx?|odt|rtf|zip|gz|tgz|rar|7z|exe|msi|dmg|apk|jpe?g|png|gif|svg|"
    r"webp|ico|mp[34]|mov|avi|wav|css|js|json|xml|rss|ics|csv|txt)$", re.IGNORECASE)
_POSTING_PATH = re.compile(
    r"/(jobs?|careers?|positions?|openings?|vacanc(y|ies)|opportunit(y|ies)|requisitions?|"
    r"job-?details?|role|roles)/[^/?#]+", re.IGNORECASE)
_POSTING_ID = re.compile(r"\d{3,}|[0-9a-f]{8}-[0-9a-f]{4}|[a-z0-9]+(-[a-z0-9]+){2,}", re.IGNORECASE)
_JOB_WORDS = re.compile(
    r"\b(developer|engineer|architect|programmer|lead|manager|analyst|consultant|specialist|"
    r"designer|scientist|administrator|tester|qa|sre|devops|intern|associate|director|head of|"
    r"officer|executive|coordinator|technician|support|sales|marketing|recruiter|accountant)\b",
    re.IGNORECASE)
_NAV_TEXT = re.compile(
    r"^(all jobs|view (all )?jobs|see (all )?(open )?(jobs|positions|roles)|open positions|"
    r"careers?|jobs|search jobs|apply( now)?|learn more|read more|join us|next|previous|more)$",
    re.IGNORECASE)
# Links to the full list of openings ("See open positions" -> /careers/jobs/).
_LISTING_TEXT = re.compile(
    r"^(see|view|browse|explore|search)( all)?( (our|current|open))* (jobs|positions|roles|openings|"
    r"vacancies|opportunities)$|^(all |current |open )?(jobs|positions|roles|openings|vacancies)$|"
    r"^(open|current) (positions|roles|openings)$|^job openings$", re.IGNORECASE)
_LISTING_PATH = re.compile(r"/(careers?|jobs?|positions|openings|vacancies|opportunities|"
                           r"open-positions|current-openings|job-openings)/?$", re.IGNORECASE)
_APPLY_TEXT = re.compile(r"^\s*(apply( now| for this (job|position|role))?|submit application)\s*$",
                         re.IGNORECASE)
_NEXT_TEXT = re.compile(r"^\s*(next( page)?|more jobs|load more|›|»|>)\s*$", re.IGNORECASE)

# Bot challenges / access walls: recorded as "blocked", never bypassed.
_CHALLENGE_MARKERS = (
    "cf-challenge", "challenge-platform", "cf_chl_opt", "cf-turnstile", "g-recaptcha",
    "h-captcha", "hcaptcha.com", "px-captcha", "_incapsula_resource", "ddos-guard",
    "verify you are human", "verifying you are human", "are you a robot",
    "attention required! | cloudflare", "just a moment...", "access denied</title>",
    "please enable cookies and reload", "datadome",
)
_JS_MARKERS = re.compile(
    r"(enable|requires?|turn on) javascript|javascript (is )?(required|disabled)|"
    r"you need to enable javascript", re.IGNORECASE)
_SPA_ROOTS = ("root", "app", "__next", "__nuxt", "svelte", "main-app", "careers-app")


@dataclass
class PageExtraction:
    jobs: list[CollectedJob] = field(default_factory=list)
    detail_links: list[str] = field(default_factory=list)  # posting pages to visit
    next_links: list[str] = field(default_factory=list)  # pagination / listing pages
    link_texts: dict[str, str] = field(default_factory=dict)  # detail link -> anchor text
    strategy: str = "none"
    errors: list[str] = field(default_factory=list)
    skipped: int = 0


# ---------------------------------------------------------- page checks ---
def parse_html(html: str) -> BeautifulSoup:
    return BeautifulSoup(html, "html.parser")


def detect_challenge(html: str) -> str | None:
    """Marker of a bot challenge / CAPTCHA / access wall, if present."""
    lowered = html[:200_000].lower()
    for marker in _CHALLENGE_MARKERS:
        if marker in lowered:
            return marker
    return None


def visible_text_length(soup: BeautifulSoup) -> int:
    body = soup.body or soup
    clone = BeautifulSoup(str(body), "html.parser")
    for tag in clone(["script", "style", "noscript", "template", "svg"]):
        tag.decompose()
    return len(" ".join(clone.get_text(" ").split()))


def needs_javascript(soup: BeautifulSoup, html: str) -> bool:
    """True when the page is an empty client-side-rendered shell: little visible
    text, plus a JS-required notice or an empty SPA mount point / many scripts."""
    if has_jsonld_jobs(soup):
        return False
    text_len = visible_text_length(soup)
    if text_len >= 400:
        return False
    noscript = " ".join(t.get_text(" ") for t in soup.find_all("noscript"))
    if _JS_MARKERS.search(noscript) or (text_len < 200 and _JS_MARKERS.search(html[:100_000])):
        return True
    for root_id in _SPA_ROOTS:
        root = soup.find(id=root_id)
        if isinstance(root, Tag) and len(root.get_text(strip=True)) < 50:
            return True
    return text_len < 150 and len(soup.find_all("script")) >= 3


# -------------------------------------------------------------- JSON-LD ---
def _jsonld_nodes(soup: BeautifulSoup, errors: list[str]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []
    for script in soup.find_all("script", type=re.compile(r"application/ld\+json", re.I))[:MAX_JSONLD_BLOCKS]:
        raw = script.string or script.get_text() or ""
        try:
            data = json.loads(raw.strip().rstrip(";"))
        except (ValueError, RecursionError):
            if len(errors) < 5:
                errors.append("invalid JSON-LD block")
            continue
        stack = [data]
        while stack and len(nodes) < MAX_JSONLD_NODES:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(reversed(item))
            elif isinstance(item, dict):
                nodes.append(item)
                for key in ("@graph", "itemListElement", "item", "mainEntity"):
                    if key in item:
                        stack.append(item[key])
    return nodes


def _is_type(node: dict[str, Any], name: str) -> bool:
    kind = node.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return any(isinstance(k, str) and k.rsplit("/", 1)[-1] == name for k in kinds)


def has_jsonld_jobs(soup: BeautifulSoup) -> bool:
    return any(_is_type(n, "JobPosting") for n in _jsonld_nodes(soup, []))


def _text(value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("name") or value.get("value") or value.get("@value")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())
    return value or None


def _first(value: Any) -> Any:
    return value[0] if isinstance(value, list) and value else value


def _location(posting: dict[str, Any]) -> dict[str, Any]:
    places = posting.get("jobLocation")
    places = places if isinstance(places, list) else [places] if places else []
    labels: list[str] = []
    city = state = country = None
    for place in places[:20]:
        if not isinstance(place, dict):
            continue
        address = place.get("address")
        if isinstance(address, str):
            labels.append(" ".join(address.split()))
            continue
        if not isinstance(address, dict):
            if name := _text(place.get("name")):
                labels.append(name)
            continue
        loc_city, loc_state = _text(address.get("addressLocality")), _text(address.get("addressRegion"))
        raw_country = _text(address.get("addressCountry"))
        loc_country = (country_from_code(raw_country) if raw_country and len(raw_country) == 2
                       else raw_country)
        parts = [p for p in (loc_city, loc_state, loc_country) if p]
        if parts:
            labels.append(", ".join(dict.fromkeys(parts)))
        if city is None and state is None and country is None:
            city, state, country = loc_city, loc_state, loc_country
    remote = RemoteType.UNKNOWN
    location_type = posting.get("jobLocationType")
    location_types = location_type if isinstance(location_type, list) else [location_type]
    if any(isinstance(t, str) and t.upper() == "TELECOMMUTE" for t in location_types):
        remote = RemoteType.REMOTE
        if not labels:
            labels.append("Remote")
    location = " | ".join(dict.fromkeys(labels))[:500] or None
    if remote == RemoteType.UNKNOWN:
        remote = remote_type_from_location(location)
    if len(places) > 1:  # several places: no single city/state/country
        city = state = None
        countries = {c for c in (_location({"jobLocation": [p]})["country"] for p in places[:20]) if c}
        country = countries.pop() if len(countries) == 1 else None
    return {"location": location, "city": city, "state": state, "country": country,
            "remote_type": remote}


def _salary(posting: dict[str, Any]) -> dict[str, Any]:
    salary = _first(posting.get("baseSalary"))
    if not isinstance(salary, dict):
        return {}
    value = salary.get("value")
    currency = _text(salary.get("currency"))
    if isinstance(value, dict):
        low = to_decimal(value.get("minValue", value.get("value")))
        high = to_decimal(value.get("maxValue", value.get("value")))
        unit = _text(value.get("unitText"))
    else:
        low = high = to_decimal(value)
        unit = _text(salary.get("unitText"))
    if low is None and high is None:
        return {}
    if low is not None and high is not None and low > high:
        return {}
    currency = currency.upper() if currency and re.fullmatch(r"[A-Za-z]{3}", currency) else None
    return {"salary_min": low, "salary_max": high, "salary_currency": currency,
            "salary_period": map_salary_period(unit)}


def _identifier(posting: dict[str, Any]) -> str | None:
    ident = _first(posting.get("identifier"))
    if isinstance(ident, dict):
        ident = ident.get("value") or ident.get("@id")
    if isinstance(ident, (int, float)) and not isinstance(ident, bool):
        ident = str(ident)
    if isinstance(ident, str) and ident.strip() and len(ident.strip()) <= 255:
        return ident.strip()
    return None


def _employment(posting: dict[str, Any]) -> EmploymentType | None:
    value = posting.get("employmentType")
    for item in value if isinstance(value, list) else [value]:
        if isinstance(item, str) and (mapped := map_employment_type(item)):
            return mapped
    return None


def job_from_jsonld(posting: dict[str, Any], page_url: str, *,
                    application_url: str | None = None) -> CollectedJob:
    """Map one schema.org JobPosting. Raises ``ValueError``/``ValidationError`` if unusable."""
    title = _text(posting.get("title")) or _text(posting.get("name"))
    if not title:
        raise ValueError("JobPosting without title")
    description_html = posting.get("description") if isinstance(posting.get("description"), str) else None
    if description_html:
        description_html = description_html[:MAX_DESCRIPTION_CHARS]
    own_url = _text(posting.get("url"))
    source_url = canonical_url(urljoin(page_url, own_url)) if own_url else None
    source_url = source_url or canonical_url(page_url) or page_url
    return CollectedJob(
        external_job_id=_identifier(posting),
        title=title[:500],
        description_html=description_html,
        description_text=html_to_text(description_html),
        employment_type=_employment(posting),
        posted_at=parse_datetime(_text(posting.get("datePosted"))),
        application_url=application_url,
        source_url=source_url,
        raw_data={"extraction": "json_ld", "page_url": page_url,
                  "hiring_organization": _text(posting.get("hiringOrganization")),
                  "valid_through": _text(posting.get("validThrough"))},
        **_location(posting),
        **_salary(posting),
    )


def extract_jsonld(soup: BeautifulSoup, page_url: str, result: PageExtraction) -> None:
    apply_url = find_apply_url(soup, page_url)
    postings = [n for n in _jsonld_nodes(soup, result.errors) if _is_type(n, "JobPosting")]
    for posting in postings:
        try:
            # The page's apply link belongs to the posting only on single-posting pages.
            result.jobs.append(job_from_jsonld(posting, page_url,
                                               application_url=apply_url if len(postings) == 1 else None))
        except (ValueError, TypeError, ValidationError) as exc:
            result.skipped += 1
            if len(result.errors) < 5:
                result.errors.append(f"JobPosting skipped: {type(exc).__name__}: {str(exc)[:150]}")
    if postings:
        result.strategy = "json_ld"


# ---------------------------------------------------------------- links ---
def in_scope(url: str, scope_hosts: set[str], path_prefix: str | None = None) -> bool:
    parts = parse_http_url(url)
    if parts is None:
        return False
    host = parts.netloc.removeprefix("www.")
    if host not in scope_hosts:
        return False
    if FILE_EXTENSIONS.search(parts.path or ""):
        return False
    return path_prefix is None or (parts.path or "/").startswith(path_prefix)


def _absolute(href: str | None, base: str) -> str | None:
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    url = urljoin(base, href.strip())
    return url.split("#", 1)[0] if parse_http_url(url) else None


def looks_like_posting_link(url: str, text: str) -> bool:
    path = urlsplit(url).path or "/"
    text = " ".join(text.split())
    if not text or len(text) > 150 or _NAV_TEXT.match(text):
        return False
    match = _POSTING_PATH.search(path)
    if not match:
        return False
    last = path.rstrip("/").rsplit("/", 1)[-1]
    return bool(_JOB_WORDS.search(text)) and bool(_POSTING_ID.search(last) or _JOB_WORDS.search(last))


def generic_links(soup: BeautifulSoup, page_url: str, scope_hosts: set[str],
                  result: PageExtraction) -> None:
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        url = _absolute(anchor.get("href"), page_url)
        if not url or not in_scope(url, scope_hosts):
            continue
        key = canonical_url(url) or url
        if key in seen or key == canonical_url(page_url):
            continue
        text = anchor.get_text(" ", strip=True)
        rel = anchor.get("rel") or []
        if looks_like_posting_link(url, text):
            seen.add(key)
            result.detail_links.append(url)
            result.link_texts[url] = text[:200]
        elif _LISTING_TEXT.match(text) and _LISTING_PATH.search(urlsplit(url).path or "/"):
            seen.add(key)
            result.next_links.append(url)
        elif "next" in rel or _NEXT_TEXT.match(text) or anchor.get("aria-label", "").lower() in (
                "next", "next page"):
            seen.add(key)
            result.next_links.append(url)


def is_listing_text(text: str) -> bool:
    return bool(_LISTING_TEXT.match(" ".join(text.split())))


def find_apply_url(soup: BeautifulSoup, page_url: str) -> str | None:
    for anchor in soup.find_all("a", href=True):
        if _APPLY_TEXT.match(anchor.get_text(" ", strip=True)):
            url = _absolute(anchor.get("href"), page_url)
            if url:
                return url
    return None


# --------------------------------------------------------- generic page ---
def _meta(soup: BeautifulSoup, *names: str) -> str | None:
    for name in names:
        tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        if isinstance(tag, Tag) and tag.get("content"):
            return " ".join(str(tag["content"]).split()) or None
    return None


def _main_content(soup: BeautifulSoup) -> Tag | None:
    for selector in ("[itemprop=description]", ".job-description", "#job-description",
                     ".job-details", "article", "main", "[role=main]"):
        found = soup.select_one(selector)
        if isinstance(found, Tag) and len(found.get_text(strip=True)) >= 200:
            return found
    return None


def generic_detail_job(soup: BeautifulSoup, page_url: str, link_text: str | None) -> CollectedJob | None:
    """A posting page without structured data: title from ``<h1>`` (must look like
    a job title), description from the main content block. Location, dates and
    employment type are left empty unless marked up with schema.org microdata."""
    h1 = soup.find("h1")
    title = " ".join(h1.get_text(" ").split()) if isinstance(h1, Tag) else ""
    if not title or len(title) > 200 or not (_JOB_WORDS.search(title) or (
            link_text and title.casefold() in " ".join(link_text.split()).casefold())):
        return None
    content = _main_content(soup)
    description_html = str(content)[:MAX_DESCRIPTION_CHARS] if content is not None else None

    def micro(prop: str) -> str | None:
        tag = soup.find(attrs={"itemprop": prop})
        if not isinstance(tag, Tag):
            return None
        value = tag.get("content") or tag.get("datetime") or tag.get_text(" ", strip=True)
        return " ".join(str(value).split())[:500] or None

    location = micro("jobLocation") or micro("addressLocality")
    return CollectedJob(
        title=title,
        description_html=description_html,
        description_text=html_to_text(description_html),
        location=location,
        remote_type=remote_type_from_location(location),
        employment_type=map_employment_type(micro("employmentType")),
        posted_at=parse_datetime(micro("datePosted")),
        application_url=find_apply_url(soup, page_url),
        source_url=canonical_url(page_url) or page_url,
        raw_data={"extraction": "html_generic", "page_url": page_url,
                  "og_title": _meta(soup, "og:title")},
    )


# ------------------------------------------------------------ CSS rules ---
RULE_KEYS = {"job_link_selector", "next_page_selector", "title_selector", "location_selector",
             "description_selector", "posted_selector", "employment_type_selector",
             "apply_selector", "id_attribute", "path_prefix"}


def validate_rules(rules: dict[str, Any]) -> dict[str, str]:
    """Only known keys with short string values; selectors must parse."""
    clean: dict[str, str] = {}
    probe = BeautifulSoup("<html></html>", "html.parser")
    for key, value in (rules or {}).items():
        if key not in RULE_KEYS:
            raise ValueError(f"unknown crawl rule '{key}'")
        if not isinstance(value, str) or not value.strip() or len(value) > 300:
            raise ValueError(f"crawl rule '{key}' must be a non-empty string")
        if key.endswith("_selector"):
            try:
                probe.select(value)
            except Exception as exc:  # soupsieve raises SelectorSyntaxError
                raise ValueError(f"invalid CSS selector for '{key}': {exc}") from None
        if key == "path_prefix" and not value.startswith("/"):
            raise ValueError("path_prefix must start with '/'")
        clean[key] = value.strip()
    return clean


def rule_links(soup: BeautifulSoup, page_url: str, scope_hosts: set[str], rules: dict[str, str],
               result: PageExtraction) -> None:
    for key, target in (("job_link_selector", result.detail_links),
                        ("next_page_selector", result.next_links)):
        if key not in rules:
            continue
        for tag in soup.select(rules[key])[:500]:
            href = tag.get("href") if tag.name == "a" else (tag.find("a", href=True) or {}).get("href")
            url = _absolute(href, page_url)
            if url and in_scope(url, scope_hosts) and url not in target:
                target.append(url)
                if key == "job_link_selector":
                    result.link_texts[url] = tag.get_text(" ", strip=True)[:200]


def rule_detail_job(soup: BeautifulSoup, page_url: str, rules: dict[str, str]) -> CollectedJob | None:
    def pick(key: str) -> Tag | None:
        found = soup.select_one(rules[key]) if key in rules else None
        return found if isinstance(found, Tag) else None

    title_tag = pick("title_selector")
    if title_tag is None:
        return None
    title = " ".join(title_tag.get_text(" ").split())
    if not title:
        return None
    description = pick("description_selector")
    description_html = str(description)[:MAX_DESCRIPTION_CHARS] if description is not None else None
    location_tag, posted_tag = pick("location_selector"), pick("posted_selector")
    employment_tag, apply_tag = pick("employment_type_selector"), pick("apply_selector")
    location = " ".join(location_tag.get_text(" ").split())[:500] or None if location_tag else None
    posted = (posted_tag.get("datetime") or posted_tag.get_text(" ", strip=True)) if posted_tag else None
    apply_href = apply_tag.get("href") if apply_tag is not None else None
    external_id = None
    if "id_attribute" in rules:
        holder = soup.find(attrs={rules["id_attribute"]: True})
        if isinstance(holder, Tag):
            external_id = str(holder.get(rules["id_attribute"])).strip()[:255] or None
    return CollectedJob(
        external_job_id=external_id,
        title=title[:500],
        description_html=description_html,
        description_text=html_to_text(description_html),
        location=location,
        remote_type=remote_type_from_location(location),
        employment_type=map_employment_type(employment_tag.get_text(" ", strip=True)) if employment_tag else None,
        posted_at=parse_datetime(str(posted)) if posted else None,
        application_url=_absolute(apply_href, page_url) if isinstance(apply_href, str) else None,
        source_url=canonical_url(page_url) or page_url,
        raw_data={"extraction": "css_rules", "page_url": page_url},
    )
