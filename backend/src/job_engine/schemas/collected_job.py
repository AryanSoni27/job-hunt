"""Common DTO produced by every collector (ATS adapters, crawler) and consumed by
the ingestion pipeline. Collectors fill only what the source explicitly states."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from job_engine.models.enums import EmploymentType, RemoteType, SalaryPeriod


class CollectedJob(BaseModel):
    model_config = ConfigDict(frozen=True)

    external_job_id: str | None = Field(default=None, max_length=255)
    title: str = Field(min_length=1, max_length=500)
    description_html: str | None = None
    description_text: str | None = None
    location: str | None = Field(default=None, max_length=500)
    city: str | None = Field(default=None, max_length=150)
    state: str | None = Field(default=None, max_length=150)
    country: str | None = Field(default=None, max_length=100)
    remote_type: RemoteType = RemoteType.UNKNOWN
    employment_type: EmploymentType | None = None
    experience_min_years: Decimal | None = None
    experience_max_years: Decimal | None = None
    salary_min: Decimal | None = None
    salary_max: Decimal | None = None
    salary_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    salary_period: SalaryPeriod | None = None
    application_url: str | None = Field(default=None, max_length=2000)
    source_url: str = Field(min_length=1, max_length=2000)
    posted_at: datetime | None = None
    raw_data: dict[str, Any] | None = None

    @field_validator("title")
    @classmethod
    def _strip_title(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("title is blank")
        return value

    @field_validator("posted_at")
    @classmethod
    def _aware(cls, value: datetime | None) -> datetime | None:
        if value is not None and value.tzinfo is None:
            raise ValueError("posted_at must be timezone-aware")
        return value
