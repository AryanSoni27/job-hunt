"""M4 adapters: Workable, Recruitee, Personio, Teamtailor, Workday (partial),
SmartRecruiters (unsupported). All HTTP is faked; fixtures are sanitized."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from job_engine.ats import (
    UnsupportedProviderError,
    get_adapter,
    is_collectable,
    provider_support,
    supported_providers,
)
from job_engine.ats.base import PayloadError
from job_engine.ats.personio import experience_range, personio_host
from job_engine.ats.workday import WorkdayAdapter, parse_identifier, posted_from_text
from job_engine.ats.xml_feed import parse_xml
from job_engine.models.enums import EmploymentType, RemoteType, SalaryPeriod
from tests.helpers import FakeTransport, fixture_text, load_fixture, make_client


def by_id(jobs):
    return {j.external_job_id: j for j in jobs}


# ---------------------------------------------------------------- registry ---
def test_registry_support_levels():
    support = provider_support()
    assert support["workable"] == support["recruitee"] == "supported"
    assert support["personio"] == support["teamtailor"] == "supported"
    assert support["workday"] == "partial"
    assert support["smartrecruiters"] == "unsupported"
    assert "smartrecruiters" not in supported_providers()
    assert "workday" in supported_providers() and is_collectable("workday")
    assert not is_collectable("smartrecruiters") and not is_collectable("nope")
    # M3 providers are unchanged (regression)
    assert {"greenhouse", "lever", "ashby"} <= set(supported_providers())


# ---------------------------------------------------------------- workable ---
def test_workable_parsing():
    result = get_adapter("workable").parse(load_fixture("ats/workable_account.json"))
    jobs = by_id(result.jobs)
    assert set(jobs) == {"AB12CD34EF", "ZZ99YY88XX"} and result.skipped == 1

    pune = jobs["AB12CD34EF"]
    assert pune.location == "Pune, Maharashtra, India"
    assert (pune.city, pune.state, pune.country) == ("Pune", "Maharashtra", "India")
    assert pune.remote_type == RemoteType.UNKNOWN  # telecommuting false is not "onsite"
    assert pune.employment_type == EmploymentType.FULL_TIME
    assert pune.application_url.endswith("/apply")
    assert pune.posted_at == datetime(2026, 11, 20, tzinfo=UTC)
    assert "Spring Boot" in pune.description_text and "- Java 17" in pune.description_text
    assert "description" not in pune.raw_data

    remote = jobs["ZZ99YY88XX"]
    assert remote.remote_type == RemoteType.REMOTE
    assert remote.employment_type == EmploymentType.CONTRACT
    assert remote.city is None and remote.location == "Germany"
    assert remote.application_url == remote.source_url


def test_workable_rejects_bad_identifier():
    with pytest.raises(PayloadError):
        get_adapter("workable").build_url("evil.com/x")


# --------------------------------------------------------------- recruitee ---
def test_recruitee_parsing():
    result = get_adapter("recruitee").parse(load_fixture("ats/recruitee_offers.json"))
    jobs = by_id(result.jobs)
    assert set(jobs) == {"501001", "501002"}
    assert result.skipped == 1  # draft is skipped deliberately (not counted), no-URL is skipped

    senior = jobs["501001"]
    assert senior.remote_type == RemoteType.HYBRID
    assert senior.employment_type == EmploymentType.FULL_TIME
    assert (senior.salary_min, senior.salary_max) == (Decimal("60000"), Decimal("75000"))
    assert senior.salary_currency == "EUR" and senior.salary_period == SalaryPeriod.YEARLY
    assert senior.posted_at == datetime(2026, 11, 28, 9, 15, tzinfo=UTC)
    assert "Requirements" in senior.description_text and "Spring Security" in senior.description_text
    assert senior.application_url.endswith("/c/new")
    assert "open_questions" not in senior.raw_data and "description" not in senior.raw_data

    intern = jobs["501002"]
    assert intern.remote_type == RemoteType.REMOTE
    assert intern.employment_type == EmploymentType.INTERNSHIP
    assert intern.salary_min is None and intern.salary_currency is None  # min > max: dropped


# ---------------------------------------------------------------- personio ---
def personio_payload():
    return {"host": "examplegmbh.jobs.personio.de",
            "root": parse_xml(fixture_text("ats/personio_feed.xml"), "personio")}


def test_personio_parsing():
    result = get_adapter("personio").parse(personio_payload())
    jobs = by_id(result.jobs)
    assert set(jobs) == {"1700001", "1700002", "1700003"} and result.skipped == 1

    backend = jobs["1700001"]
    assert backend.title == "Backend Engineer (Java / Spring)"
    assert backend.location == "Berlin / Munich" and backend.city is None
    assert backend.employment_type == EmploymentType.FULL_TIME
    assert (backend.experience_min_years, backend.experience_max_years) == (2, 5)
    assert "Your tasks" in backend.description_text and "- Hibernate" in backend.description_text
    assert backend.source_url == "https://examplegmbh.jobs.personio.de/job/1700001"
    assert backend.application_url == backend.source_url
    assert backend.posted_at == datetime(2026, 11, 15, 10, tzinfo=UTC)
    assert backend.raw_data["additionalOffices"] == ["Munich"]
    assert "jobDescriptions" not in backend.raw_data

    student = jobs["1700002"]
    assert student.city == "Pune"
    assert student.employment_type == EmploymentType.INTERNSHIP
    assert (student.experience_min_years, student.experience_max_years) == (0, 1)
    assert student.description_text == "Combined description."
    assert student.application_url.endswith("/apply")

    architect = jobs["1700003"]
    assert architect.location is None and architect.posted_at is None
    assert (architect.experience_min_years, architect.experience_max_years) == (10, None)


@pytest.mark.parametrize("raw, expected", [
    ("2-5", (2, 5)), ("lt-1", (0, 1)), ("gt-7", (7, None)), ("5-2", (None, None)),
    ("entry", (None, None)), (None, (None, None)),
])
def test_personio_experience_buckets(raw, expected):
    assert experience_range(raw) == expected


def test_personio_hosts():
    assert personio_host("acme") == "acme.jobs.personio.de"
    assert personio_host("Acme.Jobs.Personio.com") == "acme.jobs.personio.com"
    for bad in ("acme.evil.com", "acme.jobs.personio.de.evil.com", "a/b", "127.0.0.1"):
        with pytest.raises(PayloadError):
            personio_host(bad)


def test_personio_collect_over_http():
    adapter = get_adapter("personio")
    url = adapter.build_url("examplegmbh")
    client, transport, _ = make_client(
        FakeTransport({url: [(200, fixture_text("ats/personio_feed.xml"))]}))
    result = adapter.collect(client, "examplegmbh")
    assert len(result.jobs) == 3
    assert transport.calls[0].url == "https://examplegmbh.jobs.personio.de/xml?language=en"


@pytest.mark.parametrize("body", [
    "<not-closed>",
    '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><workzag-jobs>&a;</workzag-jobs>',
    "<other-root/>",
])
def test_personio_bad_xml(body):
    adapter = get_adapter("personio")
    client, _, _ = make_client(FakeTransport({adapter.build_url("x"): [(200, body)]}))
    with pytest.raises(PayloadError):
        adapter.collect(client, "x")


# -------------------------------------------------------------- teamtailor ---
def test_teamtailor_parsing():
    root = parse_xml(fixture_text("ats/teamtailor_jobs.rss"), "teamtailor")
    result = get_adapter("teamtailor").parse(root)
    jobs = by_id(result.jobs)
    assert len(jobs) == 2 and result.skipped == 1

    java = jobs["8f3c6a8e-0000-4000-8000-000000000001"]
    assert java.remote_type == RemoteType.HYBRID
    assert (java.city, java.country, java.location) == ("Stockholm", "Sweden", "Stockholm")
    assert java.posted_at == datetime(2026, 11, 23, 8, tzinfo=UTC)
    assert "Spring Boot & Kafka." in java.description_text
    assert java.raw_data["department"] == "Engineering"

    support = jobs["8f3c6a8e-0000-4000-8000-000000000002"]
    assert support.remote_type == RemoteType.REMOTE
    assert support.posted_at is None and support.location is None


def test_teamtailor_url_and_validation():
    adapter = get_adapter("teamtailor")
    assert adapter.build_url("ExampleAB") == "https://exampleab.teamtailor.com/jobs.rss"
    with pytest.raises(PayloadError):
        adapter.build_url("evil.com")
    with pytest.raises(PayloadError):
        adapter.parse({"not": "xml"})


# ----------------------------------------------------------------- workday ---
WD_LIST = "https://examplecorp.wd5.myworkdayjobs.com/wday/cxs/examplecorp/External/jobs"
WD_DETAIL = ("https://examplecorp.wd5.myworkdayjobs.com/wday/cxs/examplecorp/External"
             "/job/Pune-India/")


def test_workday_identifier():
    assert parse_identifier("ExampleCorp.wd5/External") == (
        "examplecorp.wd5.myworkdayjobs.com", "examplecorp", "External")
    assert parse_identifier("https://acme.wd1.myworkdayjobs.com/Careers/")[2] == "Careers"
    for bad in ("acme/External", "acme.wd5.evil.com/x", "acme.wd5/", "acme.wd5/a/b", "a b.wd1/x"):
        with pytest.raises(PayloadError):
            parse_identifier(bad)


def test_workday_posted_text():
    now = datetime(2026, 12, 4, 15, 30, tzinfo=UTC)
    midnight = datetime(2026, 12, 4, tzinfo=UTC)
    assert posted_from_text("Posted Today", now) == midnight
    assert posted_from_text("Posted Yesterday", now) == midnight - timedelta(days=1)
    assert posted_from_text("Posted 3 Days Ago", now) == midnight - timedelta(days=3)
    assert posted_from_text("Posted 30+ Days Ago", now) is None
    assert posted_from_text("whenever", now) is None and posted_from_text(None, now) is None


def test_workday_collect_list_and_details():
    transport = FakeTransport({
        WD_LIST: [(200, load_fixture("ats/workday_list.json"))],
        WD_DETAIL: [(200, load_fixture("ats/workday_detail.json"))],
        # the Bengaluru detail has no route -> 404 -> list data only
    })
    client, transport, _ = make_client(transport)
    result = WorkdayAdapter().collect(client, "examplecorp.wd5/External")
    jobs = by_id(result.jobs)
    assert set(jobs) == {"R-10001", "R-10002"} and result.skipped == 1  # invalid externalPath

    detailed = jobs["R-10001"]
    assert detailed.location == "Pune, India / Remote - India"
    assert detailed.country == "India"
    assert detailed.remote_type == RemoteType.REMOTE
    assert detailed.employment_type == EmploymentType.FULL_TIME
    assert "Spring" in detailed.description_text
    assert detailed.source_url.startswith("https://examplecorp.wd5.myworkdayjobs.com/External/job/")
    assert detailed.posted_at is not None and detailed.raw_data["has_detail"] is True

    list_only = jobs["R-10002"]
    assert list_only.location is None  # "2 Locations" is not a place
    assert list_only.description_text is None and list_only.posted_at is None
    assert list_only.source_url == ("https://examplecorp.wd5.myworkdayjobs.com/External"
                                    "/job/Bengaluru/Backend-Developer_R-10002")
    assert list_only.raw_data["has_detail"] is False

    post = transport.calls[0]
    assert post.method == "POST"
    assert json.loads(post.body) == {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}
    # 1 list page (3 < page size) + detail requests for the 2 valid paths only
    assert len(transport.calls) == 3
    assert not any("evil.test" in c.url for c in transport.calls)


def test_workday_pagination_and_caps():
    def page(offset, count):
        return {"total": 45, "jobPostings": [
            {"title": f"Job {i}", "externalPath": f"/job/X/Job_{i}", "bulletFields": [f"R{i}"]}
            for i in range(offset, offset + count)]}

    transport = FakeTransport({WD_LIST: [(200, page(0, 20)), (200, page(20, 20)), (200, page(40, 5))]})
    client, transport, _ = make_client(transport)
    adapter = WorkdayAdapter(max_pages=10, max_details=2)
    result = adapter.collect(client, "examplecorp.wd5/External")
    assert len(result.jobs) == 45
    posts = [c for c in transport.calls if c.method == "POST"]
    gets = [c for c in transport.calls if c.method == "GET"]
    assert [json.loads(p.body)["offset"] for p in posts] == [0, 20, 40]
    assert len(gets) == 2  # detail cap

    transport = FakeTransport({WD_LIST: [(200, page(0, 20))]})
    client, transport, _ = make_client(transport)
    result = WorkdayAdapter(max_pages=2, max_details=0).collect(client, "examplecorp.wd5/External")
    assert len(result.jobs) == 40 and len(transport.calls) == 2  # page cap


def test_workday_bad_list_payload():
    client, _, _ = make_client(FakeTransport({WD_LIST: [(200, {"error": "x"})]}))
    with pytest.raises(PayloadError):
        WorkdayAdapter().collect(client, "examplecorp.wd5/External")


# --------------------------------------------------------- smartrecruiters ---
def test_smartrecruiters_makes_no_requests():
    client, transport, _ = make_client(FakeTransport())
    adapter = get_adapter("smartrecruiters")
    with pytest.raises(UnsupportedProviderError, match="robots.txt"):
        adapter.collect(client, "examplecorp")
    with pytest.raises(UnsupportedProviderError):
        adapter.build_url("examplecorp")
    assert transport.calls == []
