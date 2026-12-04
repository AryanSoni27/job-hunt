from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from job_engine.services.normalization import (
    content_hash,
    html_to_text,
    map_employment_type,
    map_remote_type,
    map_salary_period,
    parse_datetime,
    remote_type_from_location,
    to_decimal,
)


def test_html_to_text_strips_tags_scripts_and_entities():
    html = "<p>Hello&nbsp;<b>world</b></p><script>alert(1)</script><ul><li>A</li><li>B</li></ul>"
    text = html_to_text(html)
    assert "alert" not in text and "<" not in text
    assert "Hello world" in text and "A" in text and "B" in text


def test_html_to_text_handles_entity_encoded_html():
    assert html_to_text("&lt;p&gt;Hi &amp;amp; bye&lt;/p&gt;") == "Hi & bye"


def test_html_to_text_empty():
    assert html_to_text(None) is None and html_to_text("   ") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Full-time", "full_time"), ("FullTime", "full_time"), ("full_time", "full_time"),
        ("Part Time", "part_time"), ("Internship", "internship"), ("Intern", "internship"),
        ("Contract", "contract"), ("Fixed-Term", "contract"), ("Temporary", "temporary"),
        ("Freelance", "freelance"), ("Permanent", "full_time"),
        ("Scholarship", None), ("", None), (None, None),
    ],
)
def test_employment_type(raw, expected):
    assert map_employment_type(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("remote", "remote"), ("Hybrid", "hybrid"), ("OnSite", "onsite"), ("on-site", "onsite"),
     ("unspecified", "unknown"), (None, "unknown")],
)
def test_remote_type(raw, expected):
    assert map_remote_type(raw) == expected


@pytest.mark.parametrize(
    ("location", "expected"),
    [("Remote - India", "remote"), ("Pune (Hybrid)", "hybrid"), ("Pune", "unknown"),
     ("Remoteville", "unknown"), (None, "unknown")],
)
def test_remote_from_location(location, expected):
    assert remote_type_from_location(location) == expected


def test_salary_period_and_decimal():
    assert map_salary_period("1 YEAR") == "yearly"
    assert map_salary_period("per-month-salary") == "monthly"
    assert map_salary_period("whenever") is None
    assert to_decimal("12.5") == Decimal("12.5")
    assert to_decimal(-1) is None and to_decimal("abc") is None and to_decimal(True) is None


def test_parse_datetime_variants():
    utc = timezone.utc
    assert parse_datetime("2026-11-01T09:30:00-04:00") == datetime(2026, 11, 1, 13, 30, tzinfo=utc)
    assert parse_datetime("2026-11-01T09:30:00Z") == datetime(2026, 11, 1, 9, 30, tzinfo=utc)
    assert parse_datetime("2026-11-01") == datetime(2026, 11, 1, tzinfo=utc)
    assert parse_datetime(1764000000000) == datetime.fromtimestamp(1764000000, tz=utc)
    assert parse_datetime(1764000000) == datetime.fromtimestamp(1764000000, tz=utc)
    assert parse_datetime("yesterday") is None and parse_datetime(None) is None


def test_content_hash_stable_and_sensitive():
    base = dict(title="Java Dev", description_text="Build  APIs", location="Pune",
                employment_type="full_time", remote_type="hybrid")
    assert content_hash(**base) == content_hash(**{**base, "title": "  java   DEV ",
                                                       "description_text": "Build APIs"})
    assert content_hash(**base) != content_hash(**{**base, "location": "Mumbai"})
    assert len(content_hash(**base)) == 64
