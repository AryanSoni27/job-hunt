"""Per-site extraction strategies.

A strategy turns one fetched page into jobs and links (``PageExtraction``). The
registry is consulted in order; the first strategy whose ``applies`` returns True
handles the page. Site-specific strategies are registered with ``register`` (or
configured per source as CSS rules, stored in ``company_career_sources.crawl_rules``);
the generic strategy is always last. JSON-LD JobPosting data is preferred by every
built-in strategy because it is the site's own structured statement of the job.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from bs4 import BeautifulSoup
from pydantic import ValidationError

from job_engine.crawler import extract
from job_engine.crawler.extract import PageExtraction


@dataclass
class PageContext:
    url: str  # final URL after redirects
    scope_hosts: set[str]
    kind: str  # "listing" | "detail"
    link_text: str | None = None
    rules: dict[str, str] = field(default_factory=dict)


class CrawlStrategy(ABC):
    name: str

    @abstractmethod
    def applies(self, ctx: PageContext) -> bool: ...

    @abstractmethod
    def extract(self, soup: BeautifulSoup, ctx: PageContext) -> PageExtraction: ...


def _detail_job(result: PageExtraction, build) -> None:
    try:
        job = build()
    except (ValueError, TypeError, ValidationError) as exc:
        result.skipped += 1
        result.errors.append(f"detail page skipped: {type(exc).__name__}: {str(exc)[:150]}")
        return
    if job is not None:
        result.jobs.append(job)


class CssRulesStrategy(CrawlStrategy):
    """Selectors configured for this source (``crawl_rules``)."""

    name = "css_rules"

    def applies(self, ctx: PageContext) -> bool:
        return any(k.endswith("_selector") for k in ctx.rules)

    def extract(self, soup: BeautifulSoup, ctx: PageContext) -> PageExtraction:
        result = PageExtraction(strategy=self.name)
        extract.extract_jsonld(soup, ctx.url, result)
        if ctx.kind == "listing":
            extract.rule_links(soup, ctx.url, ctx.scope_hosts, ctx.rules, result)
        if not result.jobs and (ctx.kind == "detail" or "job_link_selector" not in ctx.rules):
            _detail_job(result, lambda: extract.rule_detail_job(soup, ctx.url, ctx.rules))
        if result.jobs:
            result.strategy = "json_ld" if (result.jobs[0].raw_data or {}).get("extraction") == "json_ld" \
                else self.name
        return result


class GenericStrategy(CrawlStrategy):
    """JSON-LD first; otherwise conservative link discovery on listing pages and an
    ``<h1>``-based job only on detail pages reached from a posting link."""

    name = "generic"

    def applies(self, ctx: PageContext) -> bool:
        return True

    def extract(self, soup: BeautifulSoup, ctx: PageContext) -> PageExtraction:
        result = PageExtraction(strategy=self.name)
        extract.extract_jsonld(soup, ctx.url, result)
        if ctx.kind == "listing":  # detail pages are leaves: their links are not followed
            extract.generic_links(soup, ctx.url, ctx.scope_hosts, result)
        if ctx.kind == "detail" and not result.jobs:
            _detail_job(result, lambda: extract.generic_detail_job(soup, ctx.url, ctx.link_text))
            if result.jobs:
                result.strategy = "html_generic"
        return result


_REGISTRY: list[CrawlStrategy] = [CssRulesStrategy()]
_GENERIC = GenericStrategy()


def register(strategy: CrawlStrategy) -> None:
    """Add a site-specific strategy (checked before the built-in ones)."""
    _REGISTRY.insert(0, strategy)


def strategy_for(ctx: PageContext) -> CrawlStrategy:
    for strategy in _REGISTRY:
        if strategy.applies(ctx):
            return strategy
    return _GENERIC


def strategy_names() -> list[str]:
    return [s.name for s in _REGISTRY] + [_GENERIC.name]
