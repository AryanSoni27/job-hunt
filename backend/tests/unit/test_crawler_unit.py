"""M7 crawler: extraction strategies and bounded crawling with mocked HTTP (no DB)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from job_engine.config.settings import CrawlerConfig
from job_engine.crawler import extract
from job_engine.crawler.crawler import CareerCrawler
from job_engine.models.enums import CrawlStatus, EmploymentType, RemoteType, SalaryPeriod
from job_engine.services.safe_fetch import SafeFetcher
from tests.helpers import FakeTransport, fixture_text, make_client

PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731
HTML = {"Content-Type": "text/html; charset=utf-8"}


def page(name: str, status: int = 200):
    return (status, fixture_text(f"crawler/{name}"), HTML)


def crawler_for(routes: dict, *, renderer=None, resolver=PUBLIC, max_page_bytes=2_000_000, **config):
    transport = FakeTransport(routes)
    client, transport, _ = make_client(transport, max_retries=0)
    fetcher = SafeFetcher(client, resolver=resolver, max_page_bytes=max_page_bytes)
    return CareerCrawler(fetcher, CrawlerConfig(**config), renderer), transport


def fetched(transport: FakeTransport) -> list[str]:
    return [c.url for c in transport.calls if not c.url.endswith("/robots.txt")]


# ------------------------------------------------------------ extraction ---
def test_jsonld_graph_extraction_maps_fields_and_skips_bad_postings():
    soup = extract.parse_html(fixture_text("crawler/listing_jsonld.html"))
    result = extract.PageExtraction()
    extract.extract_jsonld(soup, "https://acme.com/careers", result)
    assert result.strategy == "json_ld"
    assert result.skipped == 1  # posting without a title
    assert "invalid JSON-LD block" in result.errors
    java, remote = result.jobs
    assert java.title == "Senior Java Developer" and java.external_job_id == "JD-1001"
    assert java.source_url == "https://acme.com/careers/jobs/jd-1001"  # tracking param removed
    assert (java.city, java.state, java.country) == ("Pune", "Maharashtra", "India")
    assert java.location == "Pune, Maharashtra, India"
    assert java.employment_type == EmploymentType.FULL_TIME
    assert java.posted_at.isoformat() == "2026-11-20T00:00:00+00:00"
    assert (java.salary_min, java.salary_max, java.salary_currency, java.salary_period) == (
        Decimal("1200000"), Decimal("1800000"), "INR", SalaryPeriod.YEARLY)
    assert "Spring Boot microservices" in java.description_text and "- Java 17" in java.description_text
    assert java.raw_data["extraction"] == "json_ld" and java.raw_data["hiring_organization"] == "Acme"
    assert remote.remote_type == RemoteType.REMOTE and remote.location == "Remote"
    assert remote.employment_type == EmploymentType.CONTRACT
    assert remote.source_url == "https://acme.com/careers"  # no own URL: the page
    assert remote.application_url is None  # several postings: page apply link not attributed


def test_generic_links_are_conservative():
    soup = extract.parse_html(fixture_text("crawler/listing_links.html"))
    result = extract.PageExtraction()
    extract.generic_links(soup, "https://globex.com/careers/jobs", {"globex.com"}, result)
    assert result.detail_links == ["https://globex.com/careers/jobs/4501-senior-java-developer",
                                   "https://www.globex.com/careers/jobs/4502-backend-engineer"]
    assert result.next_links == ["https://globex.com/careers/jobs?page=2"]
    assert result.link_texts["https://globex.com/careers/jobs/4501-senior-java-developer"] == \
        "Senior Java Developer"


def test_generic_detail_page():
    soup = extract.parse_html(fixture_text("crawler/detail_generic.html"))
    job = extract.generic_detail_job(soup, "https://globex.com/careers/jobs/4501-senior-java-developer",
                                     "Senior Java Developer")
    assert job.title == "Senior Java Developer"
    assert job.application_url == "https://globex.com/careers/apply/4501"
    assert job.employment_type == EmploymentType.FULL_TIME
    assert "Spring Boot microservices" in job.description_text and "track()" not in job.description_text
    assert job.location is None and job.posted_at is None  # not stated -> not guessed
    assert job.raw_data["extraction"] == "html_generic"


def test_generic_detail_requires_job_like_h1():
    soup = extract.parse_html("<html><h1>Our culture</h1><article>" + "x" * 300 + "</article></html>")
    assert extract.generic_detail_job(soup, "https://a.com/careers/culture", "Culture") is None


def test_page_classification():
    shell = fixture_text("crawler/spa_shell.html")
    assert extract.needs_javascript(extract.parse_html(shell), shell)
    for name in ("listing_links.html", "listing_jsonld.html", "detail_generic.html"):
        html = fixture_text(f"crawler/{name}")
        assert not extract.needs_javascript(extract.parse_html(html), html), name
    assert extract.detect_challenge(fixture_text("crawler/challenge.html"))
    assert extract.detect_challenge(fixture_text("crawler/listing_links.html")) is None


def test_malformed_html_does_not_crash():
    html = fixture_text("crawler/malformed.html")
    soup = extract.parse_html(html)
    result = extract.PageExtraction()
    extract.extract_jsonld(soup, "https://m.com/careers", result)
    extract.generic_links(soup, "https://m.com/careers", {"m.com"}, result)
    assert result.jobs == []
    assert result.detail_links == ["https://m.com/careers/jobs/77-java-developer"]


@pytest.mark.parametrize("rules, error", [
    ({"unknown": "a"}, "unknown crawl rule"),
    ({"job_link_selector": "a[[["}, "invalid CSS selector"),
    ({"title_selector": ""}, "non-empty"),
    ({"path_prefix": "careers"}, "must start with"),
])
def test_rule_validation(rules, error):
    with pytest.raises(ValueError, match=error):
        extract.validate_rules(rules)


def test_url_scope():
    scope = {"globex.com"}
    assert extract.in_scope("https://www.globex.com/careers/jobs/1", scope)
    assert not extract.in_scope("https://evil.com/careers/jobs/1", scope)
    assert not extract.in_scope("https://globex.com/files/jd.pdf", scope)
    assert not extract.in_scope("http://localhost/careers", {"localhost"})
    assert not extract.in_scope("https://globex.com/about", scope, "/careers")


# --------------------------------------------------------------- crawler ---
GLOBEX = {
    "https://globex.com/robots.txt": [(404, "")],
    "https://www.globex.com/robots.txt": [(404, "")],
    "https://globex.com/careers/jobs?page=2": [page("listing_page2.html")],
    "https://globex.com/careers/jobs/4501": [page("detail_generic.html")],
    "https://www.globex.com/careers/jobs/4502": [page("detail_jsonld.html")],
    "https://globex.com/careers/jobs/4503": [page("detail_generic.html")],
    "https://globex.com/careers/jobs": [page("listing_links.html")],
}


def test_crawl_listing_details_and_pagination():
    crawler, transport = crawler_for(dict(GLOBEX))
    result = crawler.crawl("https://globex.com/careers/jobs")
    assert result.status == CrawlStatus.SUCCEEDED
    titles = sorted(j.title for j in result.jobs)
    # 4503's page has the same h1 but a different URL -> a separate posting by URL identity
    assert titles == ["Backend Engineer", "Senior Java Developer", "Senior Java Developer"]
    assert result.strategies == {"html_generic": 2, "json_ld": 1}
    urls = fetched(transport)
    assert not any("other-site" in u or u.endswith(".pdf") or "/blog/" in u for u in urls)
    assert urls.count("https://globex.com/careers/jobs/4501-senior-java-developer") == 1  # dedupe
    backend = next(j for j in result.jobs if j.title == "Backend Engineer")
    assert backend.external_job_id == "4502" and backend.remote_type == RemoteType.REMOTE
    assert backend.application_url == "https://www.globex.com/careers/apply/4502"
    assert result.pages_fetched == 5


def test_crawl_limits_pages_and_depth():
    crawler, transport = crawler_for(dict(GLOBEX), max_pages_per_source=2)
    result = crawler.crawl("https://globex.com/careers/jobs")
    assert result.pages_fetched == 2 and result.limit_reached
    crawler, transport = crawler_for(dict(GLOBEX), max_depth=0)
    result = crawler.crawl("https://globex.com/careers/jobs")
    assert result.pages_fetched == 1 and result.status == CrawlStatus.EMPTY


def test_robots_disallow_stops_before_fetching():
    crawler, transport = crawler_for({
        "https://globex.com/robots.txt": [(200, "User-agent: *\nDisallow: /careers", {"Content-Type": "text/plain"})],
        "https://globex.com/": [page("listing_links.html")]})
    result = crawler.crawl("https://globex.com/careers/jobs")
    assert result.status == CrawlStatus.ROBOTS_DISALLOWED and fetched(transport) == []


def test_robots_unavailable_is_not_crawled():
    crawler, transport = crawler_for({"https://globex.com/robots.txt": [(500, "")]})
    assert crawler.crawl("https://globex.com/careers").status == CrawlStatus.ROBOTS_DISALLOWED
    assert fetched(transport) == []


@pytest.mark.parametrize("reply", [(403, "denied"), (429, "slow down"), page("challenge.html")])
def test_blocked_start_page(reply):
    crawler, transport = crawler_for({"https://globex.com/robots.txt": [(404, "")],
                                      "https://globex.com/careers": [reply]})
    result = crawler.crawl("https://globex.com/careers")
    assert result.status == CrawlStatus.BLOCKED and result.jobs == []
    assert len(fetched(transport)) == 1  # never retried


def test_block_mid_crawl_stops_site_and_keeps_found_jobs():
    routes = dict(GLOBEX)
    routes["https://www.globex.com/careers/jobs/4502"] = [(429, "slow down")]
    crawler, transport = crawler_for(routes)
    result = crawler.crawl("https://globex.com/careers/jobs")
    assert result.status == CrawlStatus.BLOCKED
    assert [j.title for j in result.jobs] == ["Senior Java Developer"]
    assert not any("page=2" in u for u in fetched(transport))  # nothing after the block


@pytest.mark.parametrize("url, resolver", [
    ("http://localhost/careers", PUBLIC),
    ("http://127.0.0.1/careers", PUBLIC),
    ("https://intranet.globex.com/careers", lambda host: ["10.0.0.5"]),
    ("file:///etc/passwd", PUBLIC),
])
def test_unsafe_urls_are_refused(url, resolver):
    crawler, transport = crawler_for({}, resolver=resolver)
    result = crawler.crawl(url)
    assert result.status == CrawlStatus.UNSAFE_URL and transport.calls == []


def test_redirect_to_private_network_is_refused():
    crawler, transport = crawler_for(
        {"https://globex.com/robots.txt": [(404, "")],
         "https://globex.com/careers": [(302, "", {"Location": "http://192.168.1.1/admin"})]})
    assert crawler.crawl("https://globex.com/careers").status == CrawlStatus.UNSAFE_URL


def test_size_limit_and_non_html():
    big = "<html><body>" + "x" * 20_000 + "</body></html>"
    crawler, _ = crawler_for({"https://globex.com/robots.txt": [(404, "")],
                              "https://globex.com/careers": [(200, big, HTML)]}, max_page_bytes=10_000)
    result = crawler.crawl("https://globex.com/careers")
    assert result.status == CrawlStatus.FAILED and "larger than" in result.reason
    crawler, _ = crawler_for({"https://globex.com/robots.txt": [(404, "")],
                              "https://globex.com/careers": [(200, b"%PDF-1.7", {"Content-Type": "application/pdf"})]})
    result = crawler.crawl("https://globex.com/careers")
    assert result.status == CrawlStatus.FAILED and "not HTML" in result.reason


class FakeRenderer:
    def __init__(self, html: str | Exception) -> None:
        self.html, self.calls = html, []

    def render(self, url: str) -> str:
        self.calls.append(url)
        if isinstance(self.html, Exception):
            raise self.html
        return self.html

    def close(self) -> None:
        pass


def shell_routes():
    return {"https://spa.io/robots.txt": [(404, "")], "https://spa.io/careers": [page("spa_shell.html")]}


def test_js_shell_without_renderer_is_recorded():
    crawler, _ = crawler_for(shell_routes())
    result = crawler.crawl("https://spa.io/careers")
    assert result.status == CrawlStatus.JS_REQUIRED and result.pages_rendered == 0


def test_js_shell_is_rendered_when_enabled():
    renderer = FakeRenderer(fixture_text("crawler/listing_jsonld.html"))
    crawler, _ = crawler_for(shell_routes(), renderer=renderer)
    result = crawler.crawl("https://spa.io/careers")
    assert result.status == CrawlStatus.SUCCEEDED and len(result.jobs) == 2
    assert renderer.calls == ["https://spa.io/careers"] and result.pages_rendered == 1
    crawler, _ = crawler_for(shell_routes(), renderer=renderer, js_rendering=False)
    assert crawler.crawl("https://spa.io/careers").status == CrawlStatus.JS_REQUIRED


def test_rendered_challenge_is_blocked():
    crawler, _ = crawler_for(shell_routes(), renderer=FakeRenderer(fixture_text("crawler/challenge.html")))
    assert crawler.crawl("https://spa.io/careers").status == CrawlStatus.BLOCKED


def test_css_rules_strategy():
    listing = """<html><body><p>""" + "Openings at Initech. " * 20 + """</p>
      <div class="opening"><a href="/work/r/71">Platform role</a></div>
      <div class="opening"><a href="/work/r/72">Payments role</a></div></body></html>"""
    detail = """<html><body><div data-req="REQ-71"><h2 class="t">Platform role</h2>
      <span class="loc">Pune, India (Hybrid)</span><time class="d" datetime="2026-11-01">1 Nov</time>
      <div class="body"><p>Java and Spring.</p></div><a class="go" href="/apply/71">Go</a></div></body></html>"""
    detail72 = detail.replace("REQ-71", "REQ-72").replace("Platform role", "Payments role")
    crawler, _ = crawler_for({"https://initech.com/robots.txt": [(404, "")],
                              "https://initech.com/work/r/71": [(200, detail, HTML)],
                              "https://initech.com/work/r/72": [(200, detail72, HTML)],
                              "https://initech.com/work": [(200, listing, HTML)]})
    rules = {"job_link_selector": "div.opening a", "title_selector": "h2.t", "location_selector": ".loc",
             "posted_selector": "time.d", "description_selector": ".body", "apply_selector": "a.go",
             "id_attribute": "data-req"}
    result = crawler.crawl("https://initech.com/work", rules)
    assert result.status == CrawlStatus.SUCCEEDED and result.strategies == {"css_rules": 2}
    job = result.jobs[0]
    assert (job.title, job.external_job_id, job.location) == ("Platform role", "REQ-71", "Pune, India (Hybrid)")
    assert job.remote_type == RemoteType.HYBRID and job.posted_at.year == 2026
    assert job.application_url == "https://initech.com/apply/71" and job.description_text == "Java and Spring."
    # invalid rules never crawl
    assert crawler.crawl("https://initech.com/work", {"bogus": "x"}).status == CrawlStatus.FAILED


def test_playwright_renderer_refuses_unsafe_urls_before_launching():
    from job_engine.crawler.render import PlaywrightRenderer
    from job_engine.services.safe_fetch import UnsafeUrlError

    client, _, _ = make_client(FakeTransport(), max_retries=0)
    renderer = PlaywrightRenderer(SafeFetcher(client, resolver=lambda host: ["10.1.2.3"]),
                                  user_agent="test", timeout_seconds=5, max_bytes=1000)
    for url in ("http://localhost/careers", "https://intranet.example.com/careers"):
        with pytest.raises(UnsafeUrlError):
            renderer.render(url)
    assert renderer._browser is None  # never started
    renderer.close()


def test_follows_link_to_full_listing_and_reports_ats_boards():
    landing = """<html><body><p>""" + "Life at Hooli. " * 40 + """</p>
      <a href="/careers/jobs/">See open positions</a> <a href="/careers/">Careers</a>
      <a href="/about">About us</a></body></html>"""
    crawler, transport = crawler_for({
        "https://hooli.com/robots.txt": [(404, "")],
        "https://hooli.com/careers/jobs/4501": [page("detail_generic.html")],
        "https://hooli.com/careers/jobs/": [page("listing_links.html")],
        "https://hooli.com/careers": [(200, landing, HTML)]}, max_depth=2)
    result = crawler.crawl("https://hooli.com/careers")
    assert "https://hooli.com/careers/jobs/" in fetched(transport)
    assert "https://hooli.com/about" not in fetched(transport)
    assert result.status == CrawlStatus.SUCCEEDED and result.jobs[0].title == "Senior Java Developer"

    embedded = """<html><body><p>""" + "Join Almabase. " * 40 + """</p>
      <iframe src="https://jobs.ashbyhq.com/almabase/embed"></iframe></body></html>"""
    crawler, _ = crawler_for({"https://almabase.com/robots.txt": [(404, "")],
                              "https://almabase.com/careers": [(200, embedded, HTML)]})
    result = crawler.crawl("https://almabase.com/careers")
    assert result.status == CrawlStatus.EMPTY
    assert result.ats_hints == [{"provider": "ashby", "board": "almabase"}]
    assert "ashby/almabase" in result.reason

    widget = """<html><body><p>""" + "Careers at Acko. " * 40 + """</p>
      <iframe src="https://careers.kula.ai/acko?jobs=true"></iframe>
      <iframe src="https://www.youtube.com/embed/x"></iframe></body></html>"""
    crawler, transport = crawler_for({"https://acko.com/robots.txt": [(404, "")],
                                      "https://acko.com/careers": [(200, widget, HTML)]})
    result = crawler.crawl("https://acko.com/careers")
    assert result.ats_hints == [{"provider": "embedded", "board": "careers.kula.ai"}]
    assert not any("kula" in u for u in fetched(transport))  # other hosts are never crawled

    linked = """<html><body><p>""" + "Work at Angaza. " * 40 + """</p>
      <a href="https://angaza.applytojob.com/apply">See current opportunities</a>
      <a href="https://twitter.com/angaza">Follow us</a></body></html>"""
    crawler, _ = crawler_for({"https://angaza.com/robots.txt": [(404, "")],
                              "https://angaza.com/careers": [(200, linked, HTML)]})
    assert crawler.crawl("https://angaza.com/careers").ats_hints == [
        {"provider": "linked", "board": "angaza.applytojob.com"}]
