"""Structured execution history for pipelines and background operations."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, Index, Integer, String, Text, func, text
from sqlalchemy.orm import Mapped, mapped_column, validates

from job_engine.database.base import Base
from job_engine.models.enums import ExecutionStatus, str_enum
from job_engine.models.mixins import BigIntPrimaryKeyMixin, CreatedAtMixin
from job_engine.utils.logger import redact


class SystemExecutionLog(BigIntPrimaryKeyMixin, CreatedAtMixin, Base):
    """Append-only operational log (BIGINT key: high volume, insertion-ordered).

    ``error_message`` is passed through the logger's secret redaction on assignment.
    Callers must not put credentials into ``metadata``.
    """

    __tablename__ = "system_execution_logs"

    component: Mapped[str] = mapped_column(String(100))
    operation: Mapped[str] = mapped_column(String(100))
    status: Mapped[ExecutionStatus] = mapped_column(
        str_enum(ExecutionStatus, "execution_status")
    )
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    completed_at: Mapped[datetime | None]
    duration_ms: Mapped[int | None] = mapped_column(BigInteger)
    records_processed: Mapped[int | None] = mapped_column(Integer)
    error_message: Mapped[str | None] = mapped_column(Text)
    log_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", server_default=text("'{}'::jsonb"), default=dict
    )

    @validates("error_message")
    def _redact_error(self, _key: str, value: str | None) -> str | None:
        return redact(value) if value else value

    __table_args__ = (
        CheckConstraint("duration_ms IS NULL OR duration_ms >= 0", name="duration_non_negative"),
        CheckConstraint(
            "records_processed IS NULL OR records_processed >= 0",
            name="records_non_negative",
        ),
        CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at", name="completed_after_started"
        ),
        CheckConstraint("jsonb_typeof(metadata) = 'object'", name="metadata_is_object"),
        Index(
            "ix_system_execution_logs_component_started_at",
            "component",
            text("started_at DESC"),
        ),
        Index("ix_system_execution_logs_status_started_at", "status", text("started_at DESC")),
    )
