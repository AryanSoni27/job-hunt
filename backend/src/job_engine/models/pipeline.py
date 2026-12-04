"""Daily pipeline runs and their stages (M12)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from job_engine.database.base import Base
from job_engine.models.enums import RunStatus, StageStatus, str_enum
from job_engine.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from job_engine.utils.logger import redact


def _clean(value: str | None) -> str | None:
    return redact(value)[:4000] if value else value


class PipelineRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One execution of the daily pipeline (dry runs are never stored)."""

    __tablename__ = "pipeline_runs"

    trigger: Mapped[str] = mapped_column(String(20), server_default="manual", default="manual")
    status: Mapped[RunStatus] = mapped_column(str_enum(RunStatus, "pipeline_run_status"))
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    options: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"), default=dict)
    summary: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"), default=dict)
    message: Mapped[str | None] = mapped_column(Text)

    stages: Mapped[list[PipelineStageRun]] = relationship(
        back_populates="pipeline_run", order_by="PipelineStageRun.position"
    )

    @validates("message")
    def _redact(self, _key: str, value: str | None) -> str | None:
        return _clean(value)

    __table_args__ = (
        CheckConstraint("trigger IN ('manual', 'scheduled', 'resume')", name="trigger_valid"),
        CheckConstraint("finished_at IS NULL OR finished_at >= started_at", name="finished_after_started"),
        CheckConstraint("jsonb_typeof(options) = 'object'", name="options_is_object"),
        CheckConstraint("jsonb_typeof(summary) = 'object'", name="summary_is_object"),
        Index("ix_pipeline_runs_started_at", text("started_at DESC")),
    )


class PipelineStageRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One stage of a pipeline run: status, timing, attempts, counts and the error."""

    __tablename__ = "pipeline_stage_runs"

    pipeline_run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("pipeline_runs.id", ondelete="RESTRICT"))
    position: Mapped[int] = mapped_column(Integer)
    stage: Mapped[str] = mapped_column(String(30))
    status: Mapped[StageStatus] = mapped_column(str_enum(StageStatus, "pipeline_stage_status"))
    attempts: Mapped[int] = mapped_column(server_default=text("0"), default=0)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    counts: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"), default=dict)
    message: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)

    pipeline_run: Mapped[PipelineRun] = relationship(back_populates="stages")

    @validates("message", "error")
    def _redact(self, _key: str, value: str | None) -> str | None:
        return _clean(value)

    __table_args__ = (
        UniqueConstraint("pipeline_run_id", "stage", name="uq_pipeline_stage_runs_run_stage"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint("position >= 0", name="position_non_negative"),
        CheckConstraint("duration_ms IS NULL OR duration_ms >= 0", name="duration_non_negative"),
        CheckConstraint("finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at",
                        name="finished_after_started"),
        CheckConstraint("jsonb_typeof(counts) = 'object'", name="counts_is_object"),
    )
