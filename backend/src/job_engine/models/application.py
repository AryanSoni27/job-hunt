"""Manually tracked job applications."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from job_engine.database.base import Base
from job_engine.models.enums import ApplicationStatus, str_enum
from job_engine.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from job_engine.models.candidate import CandidateProfile
    from job_engine.models.job import Job


class JobApplication(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One application per candidate per job. Never cascaded away (FKs RESTRICT)."""

    __tablename__ = "job_applications"

    candidate_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("candidate_profiles.id", ondelete="RESTRICT")
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="RESTRICT"), index=True
    )
    application_status: Mapped[ApplicationStatus] = mapped_column(
        str_enum(ApplicationStatus, "application_status"),
        server_default=ApplicationStatus.SAVED.value,
        default=ApplicationStatus.SAVED,
    )
    applied_at: Mapped[datetime | None]
    resume_version: Mapped[str | None] = mapped_column(String(100))
    cover_letter: Mapped[str | None] = mapped_column(Text)
    notes: Mapped[str | None] = mapped_column(Text)
    follow_up_at: Mapped[datetime | None]

    candidate_profile: Mapped[CandidateProfile] = relationship(back_populates="applications")
    job: Mapped[Job] = relationship(back_populates="applications")

    __table_args__ = (
        UniqueConstraint("candidate_profile_id", "job_id"),
        # Anything past "saved" (except withdrawing a saved job) implies it was submitted.
        CheckConstraint(
            "application_status IN ('saved', 'withdrawn') OR applied_at IS NOT NULL",
            name="applied_at_required_after_saved",
        ),
        Index(
            "ix_job_applications_candidate_status",
            "candidate_profile_id",
            "application_status",
        ),
        Index(
            "ix_job_applications_follow_up_at",
            "follow_up_at",
            postgresql_where=text("follow_up_at IS NOT NULL"),
        ),
    )
