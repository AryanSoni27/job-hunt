"""M5 pure logic: URL/domain normalization, name keys, ATS detection, CSV and
directory parsing, SSRF/robots-safe fetching and careers detection (HTTP faked)."""

from __future__ import annotations

import pytest

from job_engine.discovery.csv_import import CsvFormatError, parse_company_csv
from job_engine.discovery.github_lists import HiringWithoutWhiteboards
from job_engine.services.ats_detection import (
    career_links,
    detect_board,
    detect_boards_in_html,
    looks_like_careers_page,
)
from job_engine.services.career_detection import CareerDetector
from job_engine.services.safe_fetch import (
    RobotsDisallowedError,
    RobotsUnavailableError,
    SafeFetcher,
    UnsafeUrlError,
)
from job_engine.utils.text import company_match_key, company_name_problem
from job_engine.utils.urls import canonical_url, company_domain, is_public_hostname, normalize_domain
from tests.helpers import FakeTransport, fixture_text, make_client

PUBLIC = lambda host: ["93.184.216.34"]  # noqa: E731  (fake DNS: a public address)


# ------------------------------------------------------------- URLs ---
@pytest.mark.parametrize("value, expected", [
    ("https://www.Stripe.com/jobs?x=1", "stripe.com"),
    ("acme.io", "acme.io"),
    ("careers.acme.com", "acme.com"),
    ("jobs.co.uk", "jobs.co.uk"),
    ("https://www.linkedin.com/company/x", None),
    ("https://boards.greenhouse.io/acme", None),
    ("http://127.0.0.1/", None),
    ("http://localhost:8000", None),
    ("https://intranet.local", None),
    ("ftp://acme.com", None),
    ("https://user:pw@acme.com", None),
    ("not a url", None),
    (None, None),
])
def test_company_domain(value, expected):
    assert company_domain(value) == expected


def test_canonical_url_and_hosts():
    assert canonical_url("HTTP://WWW.Acme.com:443//Careers/?utm_source=x&b=2&a=1#top") == \
        "https://acme.com/Careers?a=1&b=2"
    assert canonical_url("https://acme.com/") == "https://acme.com/"
    assert normalize_domain("https://Münich-Firma.de") == "münich-firma.de".encode("idna").decode()
    assert not is_public_hostname("10.0.0.1") and not is_public_hostname("printer")
    assert is_public_hostname("acme.com")


def test_company_name_helpers():
    assert company_match_key("Acme Software Pvt. Ltd.") == company_match_key("ACME  software")
    assert company_match_key("Company") == "company"  # never reduced to empty
    assert company_name_problem("Careers") and company_name_problem("https://acme.com")
    assert company_name_problem("   ") and company_name_problem("1234")
    assert company_name_problem("x" * 151) and company_name_problem(" ".join(["w"] * 13))
    assert company_name_problem("Acme Robotics") is None


# ---------------------------------------------------------- ATS detection ---
@pytest.mark.parametrize("url, provider, board", [
    ("https://boards.greenhouse.io/acme/jobs/123", "greenhouse", "acme"),
    ("https://job-boards.greenhouse.io/acme", "greenhouse", "acme"),
    ("https://boards.greenhouse.io/embed/job_board?for=acme&b=x", "greenhouse", "acme"),
    ("https://boards-api.greenhouse.io/v1/boards/acme/jobs", "greenhouse", "acme"),
    ("https://jobs.lever.co/acme/abc-123", "lever", "acme"),
    ("https://jobs.ashbyhq.com/Acme", "ashby", "Acme"),
    ("https://apply.workable.com/Acme/j/123", "workable", "acme"),
    ("https://acme.recruitee.com/o/dev", "recruitee", "acme"),
    ("https://acme.jobs.personio.de/job/1", "personio", "acme"),
    ("https://acme.jobs.personio.com/", "personio", "acme.jobs.personio.com"),
    ("https://acme.teamtailor.com/jobs/1-dev", "teamtailor", "acme"),
    ("https://acme.wd5.myworkdayjobs.com/en-US/External/job/x", "workday", "acme.wd5/External"),
    ("https://acme.wd1.myworkdayjobs.com/Careers", "workday", "acme.wd1/Careers"),
    ("https://jobs.smartrecruiters.com/Acme1/123", "smartrecruiters", "Acme1"),
])
def test_detect_board(url, provider, board):
    found = detect_board(url)
    assert found is not None
    assert (found.provider_key, found.board_identifier) == (provider, board)
    assert found.source_url.startswith("https://")


@pytest.mark.parametrize("url", [
    "https://boards.greenhouse.io/", "https://boards.greenhouse.io/embed/job_board",
    "https://jobs.lever.co", "https://www.lever.co/careers", "https://www.teamtailor.com/en",
    "https://app.recruitee.com/login", "https://acme.wd5.myworkdayjobs.com/wday/cxs/x",
    "https://acme.com/careers", "javascript:alert(1)", "https://jobs.lever.co/a%20b",
])
def test_detect_board_negatives(url):
    assert detect_board(url) is None


def test_detect_boards_in_html_and_links():
    boards = detect_boards_in_html(fixture_text("discovery/careers_embed.html"), "https://initrode.com/careers")
    assert [(b.provider_key, b.board_identifier) for b in boards] == [("ashby", "initrode")]
    links = career_links(fixture_text("discovery/home_plain.html"), "https://initrode.com/", "initrode.com")
    assert links == ["https://initrode.com/company/work-with-us"]  # other-site/twitter ignored
    assert looks_like_careers_page(fixture_text("discovery/careers_custom.html"), "x")
    assert not looks_like_careers_page(fixture_text("discovery/not_careers.html"), "x")


# --------------------------------------------------------- CSV / directory ---
def test_parse_company_csv():
    batch = parse_company_csv(fixture_text("discovery/companies.csv"), source_name="csv:t", max_rows=100)
    names = [c.name for c in batch.candidates]
    assert names == ["Acme Software Pvt. Ltd.", "Globex", "Initech", "Careers", "Acme Software", "Hooli"]
    assert len(batch.rejected) == 1 and "name" in batch.rejected[0]["reason"]  # blank name row
    acme = batch.candidates[0]
    assert acme.website_url == "https://www.acme-software.com" and acme.country == "India"
    assert acme.headquarters_location == "Pune" and acme.source_reference == "csv:t#row2"
    assert batch.candidates[2].website_url is None and batch.candidates[2].industry is None


def test_parse_company_csv_limits_and_errors():
    text = "name\n" + "\n".join(f"Company {i}" for i in range(10))
    batch = parse_company_csv(text, source_name="csv:t", max_rows=3)
    assert len(batch.candidates) == 3 and batch.truncated
    with pytest.raises(CsvFormatError):
        parse_company_csv("website,country\nacme.com,India\n", source_name="csv:t", max_rows=3)
    with pytest.raises(CsvFormatError):
        parse_company_csv("", source_name="csv:t", max_rows=3)
    semicolon = parse_company_csv("Company;Website\nAcme;acme.com\n", source_name="csv:t", max_rows=3)
    assert semicolon.candidates[0].website_url == "acme.com"


def test_hiring_without_whiteboards_parser():
    source = HiringWithoutWhiteboards()
    batch = source.parse(fixture_text("discovery/hww_sample.md"), limit=100)
    by_name = {c.name: c for c in batch.candidates}
    assert list(by_name) == ["Acme Robotics", "Bluebird", "Cobalt Labs", "https://weird.example.com"]
    assert by_name["Acme Robotics"].careers_url == "https://acmerobotics.com/careers"
    assert by_name["Acme Robotics"].website_url is None
    assert by_name["Acme Robotics"].headquarters_location == "Pune, India / Remote"
    assert by_name["Bluebird"].careers_url == "https://jobs.lever.co/bluebird"
    assert by_name["Cobalt Labs"].website_url == "https://cobaltlabs.io"
    assert by_name["Cobalt Labs"].source_reference.endswith("#L9")
    limited = source.parse(fixture_text("discovery/hww_sample.md"), limit=2)
    assert len(limited.candidates) == 2 and limited.truncated


# ---------------------------------------------------------- safe fetching ---
def fetcher(transport: FakeTransport, resolver=PUBLIC) -> SafeFetcher:
    client, _, _ = make_client(transport, max_retries=0)
    return SafeFetcher(client, resolver=resolver)


def html(body: str) -> tuple[int, str, dict[str, str]]:
    return (200, body, {"Content-Type": "text/html; charset=utf-8"})


def test_ssrf_protection():
    private = fetcher(FakeTransport(), resolver=lambda host: ["10.1.2.3"])
    with pytest.raises(UnsafeUrlError):
        private.check_url("https://acme.com/")
    with pytest.raises(UnsafeUrlError):
        fetcher(FakeTransport()).check_url("http://169.254.169.254/latest/meta-data")
    mixed = fetcher(FakeTransport(), resolver=lambda host: ["93.184.216.34", "127.0.0.1"])
    with pytest.raises(UnsafeUrlError):
        mixed.check_url("https://acme.com/")

    def resolver(host):
        return ["127.0.0.1"] if host == "internal.acme.com" else ["93.184.216.34"]
    transport = FakeTransport({
        "https://acme.com/careers": [(302, b"", {"Location": "https://internal.acme.com/admin"})],
    })
    with pytest.raises(UnsafeUrlError):
        fetcher(transport, resolver).fetch_html("https://acme.com/careers")
    assert not any("internal" in c.url for c in transport.calls)


def test_robots_rules():
    transport = FakeTransport({
        "https://acme.com/robots.txt": [(200, "User-agent: *\nDisallow: /private\n")],
        "https://acme.com/": [html("<html><title>x</title></html>")],
        "https://blocked.com/robots.txt": [(403, b"no")],
        "https://broken.com/robots.txt": [(500, b"oops")],
    })
    safe = fetcher(transport)
    assert safe.allowed("https://acme.com/careers")
    assert not safe.allowed("https://acme.com/private/x")
    with pytest.raises(RobotsDisallowedError):
        safe.fetch_html("https://acme.com/private/x")
    assert not safe.allowed("https://blocked.com/")
    with pytest.raises(RobotsUnavailableError):
        safe.allowed("https://broken.com/")
    assert safe.allowed("https://noRobots.com/")  # 404 -> allowed
    robots_calls = [c.url for c in transport.calls if c.url.endswith("robots.txt")]
    assert robots_calls.count("https://acme.com/robots.txt") == 1  # cached


# --------------------------------------------------------- career detection ---
def detector(transport, max_pages=5) -> CareerDetector:
    return CareerDetector(fetcher(transport), career_paths=["/careers", "/jobs"], max_pages=max_pages)


def test_detects_ats_from_careers_url_without_requests():
    transport = FakeTransport()
    outcome = detector(transport).detect(domain=None, careers_url="https://jobs.lever.co/acme")
    assert outcome.status == "ats_found" and outcome.method == "url_pattern"
    assert transport.calls == []


def test_detects_board_linked_from_homepage():
    transport = FakeTransport({"https://acme.com/": [html(fixture_text("discovery/home_with_greenhouse.html"))]})
    outcome = detector(transport).detect(domain="acme.com", careers_url=None)
    assert outcome.status == "ats_found" and outcome.method == "homepage_link"
    assert [(b.provider_key, b.board_identifier) for b in outcome.boards] == [("greenhouse", "acme")]


def test_follows_careers_link_then_finds_embedded_board():
    transport = FakeTransport({
        "https://initrode.com/company/work-with-us": [html(fixture_text("discovery/careers_embed.html"))],
        "https://initrode.com/": [html(fixture_text("discovery/home_plain.html"))],
    })
    outcome = detector(transport).detect(domain="initrode.com", careers_url=None)
    assert outcome.status == "ats_found" and outcome.method == "careers_page_link"
    assert outcome.boards[0].board_identifier == "initrode"
    assert outcome.pages_fetched == 2


def test_redirect_to_ats_and_custom_page_and_soft_404():
    redirect = FakeTransport({
        "https://globex.io/careers": [(301, b"", {"Location": "https://jobs.lever.co/globex"})],
        "https://jobs.lever.co/globex": [html("<html><title>Globex jobs</title></html>")],
    })
    outcome = detector(redirect).detect(domain="globex.io", careers_url=None)
    assert outcome.status == "ats_found" and outcome.method == "redirect"
    assert outcome.boards[0].board_identifier == "globex"

    custom = FakeTransport({
        "https://umbrella.com/careers": [html(fixture_text("discovery/not_careers.html"))],
        "https://umbrella.com/jobs": [html(fixture_text("discovery/careers_custom.html"))],
    })
    outcome = detector(custom).detect(domain="umbrella.com", careers_url=None)
    assert outcome.status == "career_page_found" and outcome.career_page == "https://umbrella.com/jobs"
    assert any("not a careers page" in n for n in outcome.notes)


def test_detection_limits_and_robots():
    transport = FakeTransport()  # everything 404 (robots too -> allowed)
    outcome = detector(transport, max_pages=2).detect(domain="nothing.com", careers_url=None)
    assert outcome.status == "not_found" and outcome.pages_fetched == 2
    page_calls = [c for c in transport.calls if not c.url.endswith("robots.txt")]
    assert len(page_calls) == 2

    blocked = FakeTransport({"https://shy.com/robots.txt": [(200, "User-agent: *\nDisallow: /\n")]})
    outcome = detector(blocked).detect(domain="shy.com", careers_url=None)
    assert outcome.status == "not_found" and outcome.pages_fetched == 0
    assert all(c.url.endswith("robots.txt") for c in blocked.calls)

    broken = FakeTransport({"https://down.com/robots.txt": [(503, b"")]})
    outcome = detector(broken).detect(domain="down.com", careers_url=None)
    assert outcome.status == "skipped" and "robots" in outcome.error
