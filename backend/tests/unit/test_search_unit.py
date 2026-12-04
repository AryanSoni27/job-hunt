"""M6 pure logic: query generation, classification, title parsing, provider errors."""

from __future__ import annotations

import pytest
from ddgs.exceptions import DDGSException, RatelimitException, TimeoutException

from job_engine.config.settings import SearchConfig
from job_engine.models.enums import SearchResultClass as C
from job_engine.search.classify import classify_url, company_name_from_title
from job_engine.search.providers import (
    DdgsProvider,
    SearchBlockedError,
    SearchUnavailableError,
)
from job_engine.search.queries import generate_queries


# ----------------------------------------------------------------- queries ---
def test_query_generation_is_focused_and_rotates_roles():
    config = SearchConfig()
    plans = generate_queries(config)
    texts = [p.text for p in plans]
    assert len(texts) == len(set((p.text, p.region) for p in plans))  # no duplicates
    # first run (10 queries) covers every role, Pune first
    first_six = plans[:6]
    assert {p.tags["role"] for p in first_six} == set(config.roles)
    assert all(p.tags["location"] == "Pune" for p in first_six)
    # every query quotes a role and carries a qualifier
    for plan in plans:
        assert '"' in plan.text
        assert plan.text.startswith("site:") or "careers" in plan.text
    # broad roles are paired with Java
    assert '"Software Engineer" Java Pune careers' in texts
    assert '"Java Developer" Pune careers' in texts
    assert 'site:jobs.lever.co "Spring Boot Developer" remote' in texts
    assert any('"visa sponsorship"' in t for t in texts)
    regions = {p.region for p in plans}
    assert regions == {"in-en", "wt-wt"}
    remote = [p for p in plans if p.tags["location"] in ("remote", "international_visa")]
    assert all(p.region == "wt-wt" for p in remote)


def test_query_generation_respects_config():
    config = SearchConfig(roles=["Java Developer"], india_locations=["Pune"], ats_sites=[],
                          ats_site_locations=[])
    texts = [p.text for p in generate_queries(config)]
    assert texts == ['"Java Developer" Pune careers', '"Java Developer" "remote" worldwide careers',
                     '"Java Developer" "visa sponsorship" careers']


# ----------------------------------------------------------- classification ---
@pytest.mark.parametrize("url, kind", [
    ("https://boards.greenhouse.io/acme", C.ATS_BOARD),
    ("https://boards.greenhouse.io/acme/jobs/4012345", C.JOB_LISTING),
    ("https://jobs.lever.co/acme", C.ATS_BOARD),
    ("https://jobs.lever.co/acme/1b2c3d4e-1111-2222-3333-444455556666", C.JOB_LISTING),
    ("https://jobs.ashbyhq.com/acme/1b2c3d4e-1111-2222-3333-444455556666", C.JOB_LISTING),
    ("https://apply.workable.com/acme/j/AB12CD34EF/", C.JOB_LISTING),
    ("https://acme.wd5.myworkdayjobs.com/External/job/Pune/Dev_R1", C.JOB_LISTING),
    ("https://www.linkedin.com/jobs/view/123", C.DIRECTORY),
    ("https://in.indeed.com/q-java-developer-pune-jobs.html", C.DIRECTORY),
    ("https://www.naukri.com/java-developer-jobs-in-pune", C.DIRECTORY),
    ("https://www.simplyhired.co.in/search?q=java", C.DIRECTORY),
    ("https://de.indeed.com/jobs?q=java", C.DIRECTORY),
    ("https://weekday.works/jobs/java-developer-jobs-in-pune", C.DIRECTORY),
    ("https://careers.mastercard.com/us/en/job/R-211836/Lead-Software-Engineer", C.JOB_LISTING),
    ("https://en.wikipedia.org/wiki/Java", C.IRRELEVANT),
    ("https://www.geeksforgeeks.org/java/", C.IRRELEVANT),
    ("https://acme.com/careers", C.CAREER_PAGE),
    ("https://careers.acme.com/", C.CAREER_PAGE),
    ("https://acme.com/en/careers/", C.CAREER_PAGE),
    ("https://acme.com/careers/senior-java-developer-pune", C.JOB_LISTING),
    ("https://acme.com/jobs/12345", C.JOB_LISTING),
    ("https://acme.com/blog/how-we-hire", C.IRRELEVANT),
    ("ftp://acme.com/careers", C.IRRELEVANT),
])
def test_classify_url(url, kind):
    assert classify_url(url).kind == kind


def test_uncertain_needs_careers_words():
    assert classify_url("https://acme.com/about", "Join us - we're hiring", None).kind == C.UNCERTAIN
    board = classify_url("https://jobs.lever.co/acme/1b2c3d4e-1111-2222-3333-444455556666").board
    assert (board.provider_key, board.board_identifier) == ("lever", "acme")


@pytest.mark.parametrize("title, provider, expected", [
    ("Job Application for Senior Java Developer at Acme Corp", "greenhouse", "Acme Corp"),
    ("Jobs at Acme", None, "Acme"),
    ("Careers at Globex | Join us", None, "Globex"),
    ("Initech - Careers", None, "Initech"),
    ("Umbrella Careers", None, "Umbrella"),
    ("Hooli - Senior Backend Engineer", "lever", "Hooli"),
    ("Backend Engineer @ Pied Piper", "ashby", "Pied Piper"),
    ("Java Developer Jobs in Pune", None, None),
    ("Senior Java Developer - Remote", None, None),
    ("Java Developer - Careers", None, None),
    ("Careers", None, None),
    ("", None, None),
    (None, None, None),
])
def test_company_name_from_title(title, provider, expected):
    assert company_name_from_title(title, provider) == expected


# ---------------------------------------------------------------- provider ---
class FakeDDGS:
    def __init__(self, outcome):
        self.outcome, self.calls = outcome, []

    def text(self, query, **kwargs):
        self.calls.append((query, kwargs))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def provider_with(outcome):
    fake = FakeDDGS(outcome)
    return DdgsProvider(factory=lambda: fake), fake


def test_ddgs_provider_maps_results_and_pins_backend():
    provider, fake = provider_with([
        {"title": "Jobs at Acme", "href": "https://boards.greenhouse.io/acme", "body": "Open roles"},
        {"title": "no href"},
        {"title": "Two", "href": "https://acme.com/careers", "body": None},
    ])
    results = provider.search('"Java Developer" Pune careers', region="in-en", max_results=10)
    assert [(r.rank, r.url) for r in results] == [
        (1, "https://boards.greenhouse.io/acme"), (3, "https://acme.com/careers")]
    _, kwargs = fake.calls[0]
    assert kwargs["backend"] == "duckduckgo" and kwargs["region"] == "in-en"
    assert kwargs["max_results"] == 10


@pytest.mark.parametrize("error, expected", [
    (RatelimitException("202 Ratelimit"), SearchBlockedError),
    (DDGSException("https://html.duckduckgo.com/html 403 Forbidden"), SearchBlockedError),
    (DDGSException("CAPTCHA challenge"), SearchBlockedError),
    (TimeoutException("timed out"), SearchUnavailableError),
    (DDGSException("connection reset"), SearchUnavailableError),
])
def test_ddgs_provider_error_mapping(error, expected):
    provider, _ = provider_with(error)
    with pytest.raises(expected):
        provider.search("q", region="wt-wt", max_results=5)


def test_duckduckgo_html_parsing_and_challenges():
    from job_engine.search.providers import parse_duckduckgo_html

    html = """<html><body>
    <div class="result result--ad"><a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Ad</a></div>
    <div class="result results_links"><h2><a class="result__a"
       href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fboards.greenhouse.io%2Facme&rut=x">Jobs at Acme</a></h2>
       <a class="result__snippet">Open roles in <b>Pune</b></a></div>
    <div class="result"><a class="result__a" href="https://acme.com/careers">Acme Careers - captcha-free</a></div>
    </body></html>"""
    results = parse_duckduckgo_html(html, 10)
    assert [(r.rank, r.url) for r in results] == [
        (1, "https://boards.greenhouse.io/acme"), (2, "https://acme.com/careers")]
    assert results[0].snippet == "Open roles in Pune" and results[0].title == "Jobs at Acme"
    assert len(parse_duckduckgo_html(html, 1)) == 1
    assert parse_duckduckgo_html("<html><div class='no-results'>No results.</div></html>", 5) == []
    for blocked in ('<div id="anomaly-modal">', "<form id='challenge-form'>",
                    "<p>Please complete the CAPTCHA</p>"):
        with pytest.raises(SearchBlockedError):
            parse_duckduckgo_html(f"<html>{blocked}</html>", 5)


def test_duckduckgo_html_provider_http_errors():
    from job_engine.search.providers import DuckDuckGoHtmlProvider
    from tests.helpers import FakeTransport, make_client

    for status, expected in ((429, SearchBlockedError), (403, SearchBlockedError),
                             (500, SearchUnavailableError)):
        client, transport, _ = make_client(FakeTransport({"https://html.duckduckgo.com/": [(status, b"x")]}),
                                           max_retries=0)
        with pytest.raises(expected):
            DuckDuckGoHtmlProvider(client).search("q", region="in-en", max_results=5)
        assert len(transport.calls) == 1  # never retried
    client, transport, _ = make_client(FakeTransport({"https://html.duckduckgo.com/": [(202, b"")]}),
                                       max_retries=0)
    with pytest.raises(SearchBlockedError):
        DuckDuckGoHtmlProvider(client).search("q", region="in-en", max_results=5)
    body = transport.calls[0].body
    assert transport.calls[0].method == "POST" and "kl=in-en" in body and "q=q" in body


def test_ddgs_no_results_is_empty():
    provider, _ = provider_with(DDGSException("No results found."))
    assert provider.search("q", region="wt-wt", max_results=5) == []
