"""Candidate profile and candidate-skill mapping."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from job_engine.database.base import Base
from job_engine.models.enums import ProficiencyLevel, RemotePreference, str_enum
from job_engine.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from job_engine.models.application import JobApplication
    from job_engine.models.matching import JobMatchResult
    from job_engine.models.skill import Skill


class CandidateProfile(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A professional profile used for matching.

    One active profile is expected initially, but nothing in the schema forbids
    several (e.g. different target roles). Profiles are deactivated, not deleted.
    """

    __tablename__ = "candidate_profiles"

    full_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(50))
    current_location: Mapped[str | None] = mapped_column(String(200))
    preferred_locations: Mapped[list[str]] = mapped_column(
        server_default=text("'[]'::jsonb"), default=list
    )
    total_experience_months: Mapped[int | None] = mapped_column(Integer)
    current_job_title: Mapped[str | None] = mapped_column(String(200))
    preferred_job_titles: Mapped[list[str]] = mapped_column(
        server_default=text("'[]'::jsonb"), default=list
    )
    preferred_min_salary: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    preferred_max_salary: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    currency: Mapped[str | None] = mapped_column(String(3))
    notice_period_days: Mapped[int | None] = mapped_column(Integer)
    willing_to_relocate: Mapped[bool] = mapped_column(
        Boolean, server_default=text("false"), default=False
    )
    remote_preference: Mapped[RemotePreference] = mapped_column(
        str_enum(RemotePreference, "remote_preference"),
        server_default=RemotePreference.ANY.value,
        default=RemotePreference.ANY,
    )
    profile_summary: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)

    skills: Mapped[list[CandidateSkill]] = relationship(
        back_populates="candidate_profile",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    match_results: Mapped[list[JobMatchResult]] = relationship(
        back_populates="candidate_profile"
    )
    applications: Mapped[list[JobApplication]] = relationship(back_populates="candidate_profile")

    __table_args__ = (
        CheckConstraint("length(btrim(full_name)) > 0", name="full_name_not_blank"),
        CheckConstraint(
            "total_experience_months IS NULL OR total_experience_months >= 0",
            name="experience_non_negative",
        ),
        CheckConstraint(
            "notice_period_days IS NULL OR notice_period_days >= 0",
            name="notice_period_non_negative",
        ),
        CheckConstraint(
            "(preferred_min_salary IS NULL OR preferred_min_salary >= 0) AND "
            "(preferred_max_salary IS NULL OR preferred_max_salary >= 0) AND "
            "(preferred_min_salary IS NULL OR preferred_max_salary IS NULL "
            "OR preferred_min_salary <= preferred_max_salary)",
            name="salary_range_valid",
        ),
        CheckConstraint("currency IS NULL OR currency ~ '^[A-Z]{3}$'", name="currency_iso4217"),
        CheckConstraint(
            "jsonb_typeof(preferred_locations) = 'array'", name="preferred_locations_is_array"
        ),
        CheckConstraint(
            "jsonb_typeof(preferred_job_titles) = 'array'", name="preferred_job_titles_is_array"
        ),
    )


class CandidateSkill(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A skill held by a candidate profile. Owned by the profile (cascade delete)."""

    __tablename__ = "candidate_skills"

    candidate_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("candidate_profiles.id", ondelete="CASCADE")
    )
    skill_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("skills.id", ondelete="RESTRICT"), index=True
    )
    proficiency_level: Mapped[ProficiencyLevel | None] = mapped_column(
        str_enum(ProficiencyLevel, "proficiency_level")
    )
    experience_months: Mapped[int | None] = mapped_column(Integer)
    is_primary: Mapped[bool] = mapped_column(Boolean, server_default=text("false"), default=False)

    candidate_profile: Mapped[CandidateProfile] = relationship(back_populates="skills")
    skill: Mapped[Skill] = relationship(back_populates="candidate_skills")

    __table_args__ = (
        # Also serves lookups by candidate_profile_id (leading column).
        UniqueConstraint("candidate_profile_id", "skill_id"),
        CheckConstraint(
            "experience_months IS NULL OR experience_months >= 0",
            name="experience_non_negative",
        ),
    )

