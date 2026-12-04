"""Candidate profile input schemas (M9): API bodies and structured-file imports.

Validation only: nothing missing is filled in. Optional fields stay empty when
the user does not state them.
"""

from __future__ import annotations

import re
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from job_engine.matching.profile import parse_location_pref
from job_engine.models.enums import (
    EmploymentType,
    ProficiencyLevel,
    RemotePreference,
    SkillCategory,
)
from job_engine.services.geo import recognized_country

_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
_PHONE = re.compile(r"^\+?[0-9 ()\-]{6,30}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")


def _strip(value: str | None) -> str | None:
    if value is None:
        return None
    value = " ".join(str(value).split())
    return value or None


class SkillIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=150)
    proficiency_level: ProficiencyLevel | None = None
    experience_months: int | None = Field(default=None, ge=0, le=720)
    is_primary: bool = False
    category: SkillCategory | None = None  # only used when the skill is new

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        v = _strip(v) or ""
        if not v:
            raise ValueError("skill name is blank")
        return v


class ProfileFields(BaseModel):
    """All editable profile fields. Shared by create, update (after merge) and import."""

    model_config = ConfigDict(extra="forbid")

    full_name: str = Field(min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=320)
    phone: str | None = Field(default=None, max_length=50)
    current_location: str | None = Field(default=None, max_length=200)
    preferred_locations: list[str] = Field(default_factory=list, max_length=20)
    total_experience_months: int | None = Field(default=None, ge=0, le=720)
    current_job_title: str | None = Field(default=None, max_length=200)
    preferred_job_titles: list[str] = Field(default_factory=list, max_length=20)
    preferred_min_salary: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    preferred_max_salary: Decimal | None = Field(default=None, ge=0, max_digits=14, decimal_places=2)
    currency: str | None = None
    notice_period_days: int | None = Field(default=None, ge=0, le=365)
    willing_to_relocate: bool = False
    remote_preference: RemotePreference = RemotePreference.ANY
    profile_summary: str | None = Field(default=None, max_length=5000)
    preferred_employment_types: list[EmploymentType] = Field(default_factory=list, max_length=7)
    work_authorized_countries: list[str] = Field(default_factory=list, max_length=50)
    requires_visa_sponsorship: bool | None = None

    @field_validator("full_name", "current_location", "current_job_title", "phone", "email")
    @classmethod
    def _text(cls, v: str | None) -> str | None:
        return _strip(v)

    @field_validator("full_name")
    @classmethod
    def _name_required(cls, v: str | None) -> str:
        if not v:
            raise ValueError("full_name is blank")
        return v

    @field_validator("email")
    @classmethod
    def _email(cls, v: str | None) -> str | None:
        if v is not None and not _EMAIL.match(v):
            raise ValueError("not a valid e-mail address")
        return v

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str | None) -> str | None:
        if v is not None and not _PHONE.match(v):
            raise ValueError("phone may contain digits, spaces, ()- and a leading +")
        return v

    @field_validator("currency")
    @classmethod
    def _currency(cls, v: str | None) -> str | None:
        v = _strip(v)
        if v is None:
            return None
        if not _CURRENCY.match(v):
            raise ValueError("currency must be an upper-case ISO-4217 code such as INR")
        return v

    @field_validator("preferred_locations")
    @classmethod
    def _locations(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for i, raw in enumerate(values):
            text = _strip(raw)
            if not text:
                continue
            if len(text) > 200:
                raise ValueError("a preferred location is longer than 200 characters")
            parse_location_pref(text, i)  # raises ValueError with a helpful message
            if text.casefold() not in {o.casefold() for o in out}:
                out.append(text)
        return out

    @field_validator("preferred_job_titles")
    @classmethod
    def _titles(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for raw in values:
            text = _strip(raw)
            if text and len(text) > 200:
                raise ValueError("a job title is longer than 200 characters")
            if text and text.casefold() not in {o.casefold() for o in out}:
                out.append(text)
        return out

    @field_validator("preferred_employment_types")
    @classmethod
    def _unique_types(cls, values: list[EmploymentType]) -> list[EmploymentType]:
        return list(dict.fromkeys(values))

    @field_validator("work_authorized_countries")
    @classmethod
    def _countries(cls, values: list[str]) -> list[str]:
        out: list[str] = []
        for raw in values:
            country = recognized_country(raw)
            if country is None:
                raise ValueError(f"'{raw}' is not a recognized country")
            if country not in out:
                out.append(country)
        return out

    @model_validator(mode="after")
    def _salary(self) -> ProfileFields:
        lo, hi = self.preferred_min_salary, self.preferred_max_salary
        if lo is not None and hi is not None and lo > hi:
            raise ValueError("preferred_min_salary must not exceed preferred_max_salary")
        if (lo is not None or hi is not None) and self.currency is None:
            raise ValueError("currency is required when a salary expectation is given")
        return self


class ProfileCreate(ProfileFields):
    skills: list[SkillIn] = Field(default_factory=list, max_length=200)

    @field_validator("skills")
    @classmethod
    def _unique_skills(cls, values: list[SkillIn]) -> list[SkillIn]:
        seen: set[str] = set()
        for s in values:
            key = s.name.casefold()
            if key in seen:
                raise ValueError(f"skill '{s.name}' is listed twice")
            seen.add(key)
        return values


class ProfileUpdate(BaseModel):
    """Partial update: only fields present in the body change (null clears a field)."""

    model_config = ConfigDict(extra="forbid")

    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    current_location: str | None = None
    preferred_locations: list[str] | None = None
    total_experience_months: int | None = None
    current_job_title: str | None = None
    preferred_job_titles: list[str] | None = None
    preferred_min_salary: Decimal | None = None
    preferred_max_salary: Decimal | None = None
    currency: str | None = None
    notice_period_days: int | None = None
    willing_to_relocate: bool | None = None
    remote_preference: RemotePreference | None = None
    profile_summary: str | None = None
    preferred_employment_types: list[EmploymentType] | None = None
    work_authorized_countries: list[str] | None = None
    requires_visa_sponsorship: bool | None = None


class SkillsReplace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    skills: list[SkillIn] = Field(max_length=200)

    @field_validator("skills")
    @classmethod
    def _unique_skills(cls, values: list[SkillIn]) -> list[SkillIn]:
        return ProfileCreate._unique_skills(values)
