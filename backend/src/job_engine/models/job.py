"""Normalized job listings and job-skill mapping."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Computed,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from job_engine.database.base import Base
from job_engine.models.enums import (
    DuplicateMethod,
    DuplicateStatus,
    EmploymentType,
    JobStatus,
    RemoteType,
    SalaryPeriod,
    SeniorityLevel,
    str_enum,
)
from job_engine.models.mixins import CreatedAtMixin, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from job_engine.models.application import JobApplication
    from job_engine.models.company import Company, CompanyCareerSource
    from job_engine.models.job_history import JobSourceHistory
    from job_engine.models.matching import JobMatchResult
    from job_engine.models.skill import Skill


class Job(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A job listing as currently known.

    Jobs are never hard-deleted by the application: they move through
    ``status`` (active → expired/closed → archived) so history, matches and
    applications stay intact. Every referencing FK is RESTRICT except the
    derived ``job_skills`` (CASCADE).
    """

    __tablename__ = "jobs"

    company_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("companies.id", ondelete="RESTRICT"))
    # Nullable: a job may be added by hand (e.g. to track an application) without a source.
    career_source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("company_career_sources.id", ondelete="RESTRICT")
    )
    external_job_id: Mapped[str | None] = mapped_column(String(255))

    title: Mapped[str] = mapped_column(String(500))
    normalized_title: Mapped[str] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text)  # original (often HTML)
    description_text: Mapped[str | None] = mapped_column(Text)  # plain-text normalized

    employment_type: Mapped[EmploymentType | None] = mapped_column(
        str_enum(EmploymentType, "employment_type")
    )
    seniority_level: Mapped[SeniorityLevel | None] = mapped_column(
        str_enum(SeniorityLevel, "seniority_level")
    )
    experience_min_years: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))
    experience_max_years: Mapped[Decimal | None] = mapped_column(Numeric(4, 1))

    salary_min: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    salary_max: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    salary_currency: Mapped[str | None] = mapped_column(String(3))
    salary_period: Mapped[SalaryPeriod | None] = mapped_column(
        str_enum(SalaryPeriod, "salary_period")
    )

    location: Mapped[str | None] = mapped_column(String(500))  # as published
    city: Mapped[str | None] = mapped_column(String(150))
    state: Mapped[str | None] = mapped_column(String(150))
    country: Mapped[str | None] = mapped_column(String(100))
    remote_type: Mapped[RemoteType] = mapped_column(
        str_enum(RemoteType, "remote_type"),
        server_default=RemoteType.UNKNOWN.value,
        default=RemoteType.UNKNOWN,
    )
    # Derived from remote_type by PostgreSQL so the two can never disagree.
    is_remote: Mapped[bool] = mapped_column(
        Boolean, Computed("remote_type = 'remote'", persisted=True)
    )

    application_url: Mapped[str | None] = mapped_column(String(2000))
    source_url: Mapped[str] = mapped_column(String(2000))

    posted_at: Mapped[datetime | None]
    first_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now())
    closed_at: Mapped[datetime | None]
    status: Mapped[JobStatus] = mapped_column(
        str_enum(JobStatus, "job_status"),
        server_default=JobStatus.ACTIVE.value,
        default=JobStatus.ACTIVE,
    )

    # SHA-256 hex of the normalized content; drives change detection and
    # lets matching skip unchanged descriptions.
    content_hash: Mapped[str | None] = mapped_column(String(64))
    raw_data: Mapped[dict[str, Any] | None]  # provider-specific payload (JSONB)

    # --- M8: deduplication and lifecycle ---
    # Canonical posting URL (https, no www/tracking params/fragment) used for dedupe.
    canonical_url: Mapped[str | None] = mapped_column(String(2000))
    # Set when this row was linked as a duplicate of another job (see job_duplicates).
    duplicate_of_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="RESTRICT")
    )
    # Consecutive complete, successful fetches of the source that did not include this job.
    missed_fetch_count: Mapped[int] = mapped_column(server_default=text("0"), default=0)

    company: Mapped[Company] = relationship(back_populates="jobs")
    career_source: Mapped[CompanyCareerSource | None] = relationship(back_populates="jobs")
    skills: Mapped[list[JobSkill]] = relationship(
        back_populates="job", cascade="all, delete-orphan", passive_deletes=True
    )
    history: Mapped[list[JobSourceHistory]] = relationship(
        back_populates="job", order_by="JobSourceHistory.discovered_at"
    )
    match_results: Mapped[list[JobMatchResult]] = relationship(back_populates="job")
    applications: Mapped[list[JobApplication]] = relationship(back_populates="job")

    __table_args__ = (
        CheckConstraint("length(btrim(title)) > 0", name="title_not_blank"),
        CheckConstraint("length(btrim(source_url)) > 0", name="source_url_not_blank"),
        CheckConstraint(
            "(salary_min IS NULL OR salary_min >= 0) AND (salary_max IS NULL OR salary_max >= 0) "
            "AND (salary_min IS NULL OR salary_max IS NULL OR salary_min <= salary_max)",
            name="salary_range_valid",
        ),
        CheckConstraint(
            "salary_currency IS NULL OR salary_currency ~ '^[A-Z]{3}$'",
            name="salary_currency_iso4217",
        ),
        CheckConstraint(
            "(experience_min_years IS NULL OR experience_min_years >= 0) AND "
            "(experience_max_years IS NULL OR experience_max_years >= 0) AND "
            "(experience_min_years IS NULL OR experience_max_years IS NULL "
            "OR experience_min_years <= experience_max_years)",
            name="experience_range_valid",
        ),
        CheckConstraint("last_seen_at >= first_seen_at", name="seen_dates_ordered"),
        CheckConstraint(
            "content_hash IS NULL OR content_hash ~ '^[0-9a-f]{64}$'",
            name="content_hash_sha256_hex",
        ),
        CheckConstraint(
            "raw_data IS NULL OR jsonb_typeof(raw_data) = 'object'", name="raw_data_is_object"
        ),
        # --- uniqueness: a source never yields the same posting twice ---
        # With an external ID: unique per source (IDs are only unique within a board).
        Index(
            "uq_jobs_source_external_id",
            "career_source_id",
            "external_job_id",
            unique=True,
            postgresql_where=text("external_job_id IS NOT NULL"),
        ),
        # Without an external ID: the posting URL identifies it within the source.
        Index(
            "uq_jobs_source_url_without_external_id",
            "career_source_id",
            "source_url",
            unique=True,
            postgresql_where=text("external_job_id IS NULL"),
        ),
        # --- query indexes ---
        Index("ix_jobs_company_id_status", "company_id", "status"),
        Index("ix_jobs_career_source_id", "career_source_id"),
        Index("ix_jobs_normalized_title", "normalized_title"),
        Index("ix_jobs_status_posted_at", "status", text("posted_at DESC")),
        Index("ix_jobs_status_last_seen_at", "status", "last_seen_at"),
        Index("ix_jobs_country_city", "country", "city"),
        Index("ix_jobs_remote_type_status", "remote_type", "status"),
        Index("ix_jobs_content_hash", "content_hash"),
        Index("ix_jobs_company_id_canonical_url", "company_id", "canonical_url"),
        Index("ix_jobs_company_id_normalized_title", "company_id", "normalized_title"),
        Index("ix_jobs_duplicate_of_job_id", "duplicate_of_job_id"),
        CheckConstraint("missed_fetch_count >= 0", name="missed_fetch_count_non_negative"),
        CheckConstraint("duplicate_of_job_id IS NULL OR duplicate_of_job_id <> id",
                        name="not_duplicate_of_self"),
    )


class JobSkill(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """Skill extracted from a job. Derived data: deleted with its job (CASCADE)."""

    __tablename__ = "job_skills"

    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"))
    skill_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("skills.id", ondelete="RESTRICT"), index=True
    )
    is_required: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
    confidence_score: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))

    job: Mapped[Job] = relationship(back_populates="skills")
    skill: Mapped[Skill] = relationship(back_populates="job_skills")

    __table_args__ = (
        UniqueConstraint("job_id", "skill_id"),
        CheckConstraint(
            "confidence_score IS NULL OR (confidence_score >= 0 AND confidence_score <= 1)",
            name="confidence_score_range",
        ),
    )


class JobDuplicate(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Audit record of a duplicate relationship between two jobs (M8).

    ``linked`` pairs were linked automatically by a strong rule (same canonical URL
    or identical content of the same company); ``candidate`` pairs only look similar
    and wait for manual review (``confirmed`` / ``rejected``). Rows are never merged
    or deleted: the duplicate keeps its own history and points at the canonical job
    through ``jobs.duplicate_of_job_id``.
    """

    __tablename__ = "job_duplicates"

    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="RESTRICT"))
    duplicate_of_job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="RESTRICT"))
    method: Mapped[DuplicateMethod] = mapped_column(str_enum(DuplicateMethod, "duplicate_method"))
    status: Mapped[DuplicateStatus] = mapped_column(str_enum(DuplicateStatus, "duplicate_status"))
    score: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    reason: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"), default=dict)
    reviewed_at: Mapped[datetime | None]
    review_note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("job_id", "duplicate_of_job_id", name="uq_job_duplicates_pair"),
        CheckConstraint("job_id <> duplicate_of_job_id", name="distinct_jobs"),
        CheckConstraint("score IS NULL OR (score >= 0 AND score <= 1)", name="score_range"),
        CheckConstraint("jsonb_typeof(reason) = 'object'", name="reason_is_object"),
        Index("ix_job_duplicates_status", "status"),
        Index("ix_job_duplicates_duplicate_of_job_id", "duplicate_of_job_id"),
    )
