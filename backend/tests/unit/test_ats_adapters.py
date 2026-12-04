from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from job_engine.ats import get_adapter, supported_providers
from job_engine.ats.base import PayloadError
from job_engine.http_client import NotFoundError
from tests.helpers import FakeTransport, load_fixture, make_client


def by_id(jobs):
    return {j.external_job_id: j for j in jobs}


def test_registry():
    assert {"greenhouse", "lever", "ashby"} <= set(supported_providers())
    assert get_adapter("nope") is None


# -------------------------------------------------------------- greenhouse ---
def test_greenhouse_parsing():
    result = get_adapter("greenhouse").parse(load_fixture("ats/greenhouse_board.json"))
    jobs = by_id(result.jobs)
    assert len(result.jobs) == 3 and result.skipped == 1  # 1004 has no title

    first = jobs["1001"]
    assert first.title == "Backend Engineer (Java)"
    assert first.location == "Pune, Maharashtra, India"
    assert first.description_html.startswith("<h2>About the role</h2>")  # unescaped
    assert "Spring Boot" in first.description_text and "<" not in first.description_text
    assert first.posted_at == datetime(2026, 11, 1, 13, 30, tzinfo=timezone.utc)
    assert first.source_url == first.application_url
    assert first.remote_type == "unknown"  # not stated -> unknown, never "onsite"
    assert first.employment_type is None  # Greenhouse board API does not state it
    assert "content" not in first.raw_data and first.raw_data["id"] == 1001

    assert jobs["1002"].remote_type == "remote"
    assert jobs["1002"].posted_at is not None  # falls back to updated_at
    missing = jobs["1003"]
    assert missing.location is None and missing.description_text is None
    assert missing.posted_at is None


def test_greenhouse_url_escapes_board():
    url = get_adapter("greenhouse").build_url("a b/c")
    assert url == "https://boards-api.greenhouse.io/v1/boards/a%20b%2Fc/jobs?content=true"


# ------------------------------------------------------------------- lever ---
def test_lever_parsing():
    result = get_adapter("lever").parse(load_fixture("ats/lever_board.json"))
    jobs = by_id(result.jobs)
    assert len(jobs) == 3 and result.skipped == 0

    java = jobs["a1b2c3d4-0000-4000-8000-000000000001"]
    assert java.employment_type == "full_time"
    assert java.remote_type == "hybrid"
    assert java.country == "India"
    assert java.location == "Bengaluru"
    assert java.application_url.endswith("/apply")
    assert java.posted_at == datetime.fromtimestamp(1764000000, tz=timezone.utc)
    assert "Requirements" in java.description_text and "1+ years Java" in java.description_text
    assert (java.salary_min, java.salary_max, java.salary_currency, java.salary_period) == (
        Decimal(1200000), Decimal(1800000), "INR", "yearly"
    )

    intern = jobs["a1b2c3d4-0000-4000-8000-000000000002"]
    assert intern.employment_type == "internship"
    assert intern.remote_type == "remote"  # from explicit "Remote" location
    assert intern.country is None  # unknown code is not guessed
    assert intern.application_url == intern.source_url

    support = jobs["a1b2c3d4-0000-4000-8000-000000000003"]
    assert support.employment_type is None  # "Scholarship" is not mapped
    assert support.posted_at is None and support.salary_min is None


# ------------------------------------------------------------------- ashby ---
def test_ashby_parsing():
    result = get_adapter("ashby").parse(load_fixture("ats/ashby_board.json"))
    jobs = by_id(result.jobs)
    assert len(jobs) == 2  # unlisted job excluded

    senior = jobs["6f1c0000-0000-4000-8000-0000000000a1"]
    assert senior.remote_type == "remote" and senior.employment_type == "full_time"
    assert (senior.city, senior.state, senior.country) == ("New York", "NY", "United States")
    # Salary component only, never equity.
    assert (senior.salary_min, senior.salary_max, senior.salary_currency) == (
        Decimal(150000), Decimal(190000), "USD"
    )
    assert senior.salary_period == "yearly"
    assert "descriptionHtml" not in senior.raw_data

    contract = jobs["6f1c0000-0000-4000-8000-0000000000a2"]
    assert contract.employment_type == "contract"
    assert contract.remote_type == "unknown"  # isRemote false is not "onsite"
    assert contract.description_text == "Plain text only."
    assert contract.salary_min is None


def test_ashby_url_requests_compensation():
    assert get_adapter("ashby").build_url("acme").endswith("/acme?includeCompensation=true")


# ---------------------------------------------------------- malformed data ---
@pytest.mark.parametrize(
    ("provider", "payload"),
    [
        ("greenhouse", {"unexpected": []}),
        ("greenhouse", {"jobs": "not a list"}),
        ("lever", {"error": "x"}),
        ("ashby", ["not", "an", "object"]),
        ("ashby", None),
    ],
)
def test_wrong_structure_raises_payload_error(provider, payload):
    with pytest.raises(PayloadError):
        get_adapter(provider).parse(payload)


def test_non_dict_postings_are_skipped():
    result = get_adapter("lever").parse([1, "x", None])
    assert result.jobs == [] and result.skipped == 3


def test_bad_field_types_skip_one_posting_only():
    payload = {"jobs": [
        {"id": 1, "title": "Good", "absolute_url": "https://x.test/1"},
        {"id": 2, "title": "Bad", "absolute_url": None},
    ]}
    result = get_adapter("greenhouse").parse(payload)
    assert [j.title for j in result.jobs] == ["Good"]
    assert result.skipped == 1 and result.errors


# --------------------------------------------------------- fetch via client ---
def test_collect_uses_http_client():
    adapter = get_adapter("ashby")
    transport = FakeTransport({adapter.build_url("examplecorp"):
                               [(200, load_fixture("ats/ashby_board.json"))]})
    client, transport, _ = make_client(transport)
    result = adapter.collect(client, "examplecorp")
    assert len(result.jobs) == 2
    assert transport.calls[0].url.startswith("https://api.ashbyhq.com/posting-api/job-board/")


def test_collect_propagates_http_errors():
    client, _, _ = make_client(FakeTransport())  # every URL -> 404
    with pytest.raises(NotFoundError):
        get_adapter("lever").collect(client, "missing")
