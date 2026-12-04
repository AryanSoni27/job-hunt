"""M8 deterministic normalization: titles, locations, experience, salary, URLs, dates."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from job_engine.models.enums import EmploymentType, RemoteType, SalaryPeriod
from job_engine.schemas.collected_job import CollectedJob
from job_engine.services.dedupe import title_similarity
from job_engine.services.geo import normalize_country, recognized_country
from job_engine.services.job_ingest import job_values
from job_engine.services.job_normalizer import (
    clean_http_url,
    normalize_job,
    parse_experience,
    split_location,
)
from job_engine.services.normalization import normalize_title
from job_engine.utils.urls import canonical_url

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)


def dto(**overrides) -> CollectedJob:
    base = {"title": "Java Developer", "source_url": "https://acme.com/jobs/1"}
    return CollectedJob(**{**base, **overrides})


@pytest.mark.parametrize("raw, expected", [
    ("Sr. Java Developer (m/w/d)", "senior java developer"),
    ("Senior Java Developer", "senior java developer"),
    ("SENIOR  JAVA   DEVELOPER", "senior java developer"),
    ("Software Engineer II - Back-End [R-1234]", "software engineer 2 backend"),
    ("Lead SDE (Req ID: 4567)", "lead software development engineer"),
    ("Full Stack Engineer", "fullstack engineer"),
    ("Java Engg, Pune", "java engineer pune"),
    ("C++ / C# Dev", "c++ c# developer"),
    (".NET Developer", ".net developer"),
    ("Jr. Backend Dev", "junior backend developer"),
])
def test_title_variants(raw, expected):
    assert normalize_title(raw) == expected


def test_title_normalization_is_idempotent():
    for raw in ("Sr. Java Developer (m/w/d)", "Software Engineer II - Back-End"):
        once = normalize_title(raw)
        assert normalize_title(once) == once


@pytest.mark.parametrize("raw, expected", [
    ("IN", "India"), ("India", "India"), ("india", "India"), ("USA", "United States"),
    ("United States of America", "United States"), ("UK", "United Kingdom"),
    ("Deutschland", "Germany"), ("Atlantis", "Atlantis"), ("  India ", "India"), (None, None),
])
def test_country_normalization(raw, expected):
    assert normalize_country(raw) == expected


def test_recognized_country_never_guesses():
    assert recognized_country("Pune") is None and recognized_country("XX") is None
    assert recognized_country("in") is None  # lower-case 2 letters are not taken as codes


@pytest.mark.parametrize("location, expected", [
    ("Pune, Maharashtra, India", ("Pune", "Maharashtra", "India")),
    ("Bangalore, India", ("Bengaluru", None, "India")),
    ("Remote, India", (None, None, "India")),
    ("India", (None, None, "India")),
    ("Pune", (None, None, None)),  # no country stated -> nothing inferred
    ("Pune, India | Bengaluru, India", (None, None, None)),  # multi-location
    ("Pune or Mumbai, India", (None, None, None)),
    ("Somewhere, Narnia", (None, None, None)),
])
def test_split_location(location, expected):
    parts = split_location(location)
    assert (parts["city"], parts["state"], parts["country"]) == expected


@pytest.mark.parametrize("text, expected", [
    ("We need 3-5 years of experience with Java.", (Decimal("3"), Decimal("5"))),
    ("Experience: 2 to 4 yrs in Spring Boot", (Decimal("2"), Decimal("4"))),
    ("5+ years of professional experience", (Decimal("5"), None)),
    ("Minimum 3 years experience required", (Decimal("3"), None)),
    ("At least 1.5 years of hands-on experience", (Decimal("1.5"), None)),
    ("Founded 10 years ago, we build software.", None),  # no 'experience' nearby
    ("3-5 years experience in Java; 8+ years experience for lead", None),  # ambiguous
    ("10-3 years experience", None),  # invalid range
    ("", None), (None, None),
])
def test_parse_experience(text, expected):
    assert parse_experience(text) == expected


def test_normalize_job_derives_only_stated_values():
    job = normalize_job(dto(
        title="  Senior Java Developer (Remote)  ",
        location="Pune, Maharashtra, IN",
        description_html="<p>Need 3-5 years of experience in Java.</p><script>x()</script>",
        application_url="mailto:jobs@acme.com",
        posted_at=datetime(2026, 11, 30, 10, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))),
        raw_data={"id": 1}), now=NOW)
    assert job.title == "Senior Java Developer (Remote)"
    assert (job.city, job.state, job.country) == ("Pune", "Maharashtra", "India")
    assert job.remote_type == RemoteType.REMOTE  # explicit in the title
    assert (job.experience_min_years, job.experience_max_years) == (Decimal("3"), Decimal("5"))
    assert job.description_text == "Need 3-5 years of experience in Java." and "x()" not in job.description_text
    assert job.application_url is None
    assert job.posted_at == datetime(2026, 11, 30, 4, 30, tzinfo=timezone.utc)
    assert job.raw_data["id"] == 1
    assert job.raw_data["_normalization"] == [{"field": "application_url",
                                               "action": "dropped: not a public http(s) URL",
                                               "original": "mailto:jobs@acme.com"}]
    # nothing invented
    assert job.salary_min is None and job.employment_type is None


def test_normalize_job_does_not_infer_missing_values():
    job = normalize_job(dto(title="Java Developer", location="Pune"), now=NOW)
    assert (job.city, job.country, job.remote_type) == (None, None, RemoteType.UNKNOWN)
    assert job.experience_min_years is None and job.employment_type is None


def test_salary_and_date_sanity():
    swapped = normalize_job(dto(salary_min=Decimal("200"), salary_max=Decimal("100"), salary_currency="INR",
                                salary_period=SalaryPeriod.YEARLY), now=NOW)
    assert swapped.salary_min is None and swapped.salary_max is None and swapped.salary_currency is None
    assert swapped.raw_data["_normalization"][0]["action"] == "dropped: min > max"
    ok = normalize_job(dto(salary_min=Decimal("0"), salary_max=Decimal("1800000"), salary_currency="INR",
                           salary_period=SalaryPeriod.YEARLY), now=NOW)
    assert (ok.salary_min, ok.salary_max, ok.salary_currency) == (None, Decimal("1800000"), "INR")
    future = normalize_job(dto(posted_at=NOW + timedelta(days=30)), now=NOW)
    assert future.posted_at is None and future.raw_data["_normalization"][0]["field"] == "posted_at"


def test_employment_from_explicit_title_words_only():
    assert normalize_job(dto(title="Java Intern"), now=NOW).employment_type == EmploymentType.INTERNSHIP
    assert normalize_job(dto(title="Java Developer - Contract"), now=NOW).employment_type == EmploymentType.CONTRACT
    assert normalize_job(dto(title="Internal Tools Developer"), now=NOW).employment_type is None
    stated = normalize_job(dto(title="Java Intern", employment_type=EmploymentType.FULL_TIME), now=NOW)
    assert stated.employment_type == EmploymentType.FULL_TIME  # the source wins


def test_control_characters_are_removed():
    job = normalize_job(dto(title="Java\x00 Developer", description_text="a\x00b"), now=NOW)
    assert job.title == "Java Developer" and job.description_text == "a b"


def test_normalize_job_is_idempotent():
    original = dto(title="Sr. Java Dev", location="Bangalore, India", country="IN",
                   description_html="<p>5+ years of experience</p>",
                   salary_min=Decimal("5"), salary_max=Decimal("1"), posted_at=NOW + timedelta(days=9))
    once = normalize_job(original, now=NOW)
    twice = normalize_job(once, now=NOW)
    assert once == twice


def test_urls_and_hashes():
    assert clean_http_url(" https://acme.com/jobs/1#apply ") == "https://acme.com/jobs/1"
    assert clean_http_url("javascript:alert(1)") is None
    assert clean_http_url("http://localhost/jobs") is None
    assert canonical_url("http://www.Acme.com/jobs/1/?utm_source=x&b=2&a=1#top") == \
        "https://acme.com/jobs/1?a=1&b=2"
    a = job_values(normalize_job(dto(title="Sr. Java Developer", source_url="https://acme.com/jobs/1?utm_source=li",
                                     description_text="Build services"), now=NOW))
    b = job_values(normalize_job(dto(title="Senior  Java Developer", source_url="https://www.acme.com/jobs/1",
                                     description_text="Build   services"), now=NOW))
    assert a["canonical_url"] == b["canonical_url"] == "https://acme.com/jobs/1"
    assert a["content_hash"] == b["content_hash"]  # same normalized content
    c = job_values(normalize_job(dto(title="Senior Java Developer", description_text="Other text"), now=NOW))
    assert c["content_hash"] != a["content_hash"]


def test_title_similarity():
    assert title_similarity("senior java developer", "senior java developer") == 1
    assert title_similarity("senior java developer", "java developer") < 0.85
    assert title_similarity("", "java") == 0
