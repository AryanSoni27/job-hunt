"""Candidate-job match evaluations and the matching queue (M9)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from job_engine.database.base import Base
from job_engine.models.enums import MatchRecommendation, MatchTaskStatus, str_enum
from job_engine.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from job_engine.models.candidate import CandidateProfile
    from job_engine.models.job import Job

_SCORES = ("overall_score", "skill_score", "experience_score", "location_score", "employment_score")


def _score(nullable: bool = True) -> Mapped[Any]:
    return mapped_column(Numeric(5, 2), nullable=nullable)


class JobMatchResult(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One evaluation of a job for a candidate profile.

    History: every evaluation is kept. ``is_latest`` marks the current one
    (at most one per candidate/job, enforced by a partial unique index).

    Skip unchanged work: an evaluation is identified by its inputs —
    ``job_content_hash`` + ``profile_hash`` + ``model_name`` + ``prompt_version``.
    The unique constraint on those makes re-evaluating identical inputs impossible;
    any change to the job text, profile, model or prompt yields a new row.
    """

    __tablename__ = "job_match_results"

    candidate_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("candidate_profiles.id", ondelete="RESTRICT")
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="RESTRICT"), index=True
    )

    overall_score: Mapped[Decimal] = _score(nullable=False)
    skill_score: Mapped[Decimal | None] = _score()
    experience_score: Mapped[Decimal | None] = _score()
    location_score: Mapped[Decimal | None] = _score()
    employment_score: Mapped[Decimal | None] = _score()
    recommendation: Mapped[MatchRecommendation] = mapped_column(
        str_enum(MatchRecommendation, "match_recommendation")
    )
    explanation: Mapped[str | None] = mapped_column(Text)
    missing_required_skills: Mapped[list[str]] = mapped_column(
        server_default=text("'[]'::jsonb"), default=list
    )
    missing_preferred_skills: Mapped[list[str]] = mapped_column(
        server_default=text("'[]'::jsonb"), default=list
    )
    matching_details: Mapped[dict[str, Any] | None]

    job_content_hash: Mapped[str] = mapped_column(String(64))
    profile_hash: Mapped[str] = mapped_column(String(64))
    model_name: Mapped[str] = mapped_column(String(100))
    prompt_version: Mapped[str] = mapped_column(String(50))
    is_latest: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
    evaluated_at: Mapped[datetime] = mapped_column(server_default=func.now())

    candidate_profile: Mapped[CandidateProfile] = relationship(back_populates="match_results")
    job: Mapped[Job] = relationship(back_populates="match_results")

    __table_args__ = (
        CheckConstraint(
            " AND ".join(f"({s} IS NULL OR ({s} >= 0 AND {s} <= 100))" for s in _SCORES),
            name="scores_0_to_100",
        ),
        CheckConstraint(
            "jsonb_typeof(missing_required_skills) = 'array' AND "
            "jsonb_typeof(missing_preferred_skills) = 'array'",
            name="missing_skills_are_arrays",
        ),
        CheckConstraint(
            "job_content_hash ~ '^[0-9a-f]{64}$' AND profile_hash ~ '^[0-9a-f]{64}$'",
            name="hashes_sha256_hex",
        ),
        UniqueConstraint(
            "candidate_profile_id",
            "job_id",
            "job_content_hash",
            "profile_hash",
            "model_name",
            "prompt_version",
            name="uq_job_match_results_inputs",
        ),
        Index(
            "uq_job_match_results_latest",
            "candidate_profile_id",
            "job_id",
            unique=True,
            postgresql_where=text("is_latest"),
        ),
        # "Best current matches for this candidate".
        Index(
            "ix_job_match_results_latest_by_score",
            "candidate_profile_id",
            text("overall_score DESC"),
            postgresql_where=text("is_latest"),
        ),
    )


class JobMatchTask(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Matching queue entry for one candidate/job pair (M9).

    Stage 1 (deterministic) writes ``status`` = excluded (with reasons) or pending
    (with a prescore). Stage 2 (Claude CLI) picks pending tasks, and on success
    points ``match_result_id`` at the stored evaluation. A change of the job's or
    the profile's matching hash re-screens the task. AI being unavailable simply
    leaves tasks pending; nothing else waits for them.
    """

    __tablename__ = "job_match_tasks"

    candidate_profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("candidate_profiles.id", ondelete="RESTRICT")
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("jobs.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[MatchTaskStatus] = mapped_column(str_enum(MatchTaskStatus, "match_task_status"))
    job_content_hash: Mapped[str] = mapped_column(String(64))
    profile_hash: Mapped[str] = mapped_column(String(64))
    prescore: Mapped[Decimal | None] = _score()
    screening: Mapped[dict[str, Any]] = mapped_column(
        server_default=text("'{}'::jsonb"), default=dict
    )
    exclusion_reasons: Mapped[list[Any]] = mapped_column(
        server_default=text("'[]'::jsonb"), default=list
    )
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"), default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    next_attempt_at: Mapped[datetime | None]
    match_result_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("job_match_results.id", ondelete="RESTRICT")
    )
    screened_at: Mapped[datetime] = mapped_column(server_default=func.now())
    evaluated_at: Mapped[datetime | None]

    job: Mapped[Job] = relationship()
    match_result: Mapped[JobMatchResult | None] = relationship()

    __table_args__ = (
        UniqueConstraint("candidate_profile_id", "job_id", name="uq_job_match_tasks_pair"),
        CheckConstraint("prescore IS NULL OR (prescore >= 0 AND prescore <= 100)",
                        name="prescore_0_to_100"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint("jsonb_typeof(screening) = 'object'", name="screening_is_object"),
        CheckConstraint("jsonb_typeof(exclusion_reasons) = 'array'",
                        name="exclusion_reasons_is_array"),
        CheckConstraint(
            "job_content_hash ~ '^[0-9a-f]{64}$' AND profile_hash ~ '^[0-9a-f]{64}$'",
            name="hashes_sha256_hex",
        ),
        CheckConstraint("status <> 'completed' OR match_result_id IS NOT NULL",
                        name="completed_has_result"),
        # "next pending tasks for this candidate, best prescore first"
        Index("ix_job_match_tasks_queue", "candidate_profile_id", "status",
              text("prescore DESC")),
    )
