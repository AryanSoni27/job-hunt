"""Discovery runs and per-job change history."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from job_engine.database.base import Base
from job_engine.models.enums import DiscoveryRunType, JobChangeType, RunStatus, str_enum
from job_engine.models.mixins import (
    BigIntPrimaryKeyMixin,
    CreatedAtMixin,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
)
from job_engine.utils.logger import redact

if TYPE_CHECKING:
    from job_engine.models.job import Job

_COUNTERS = (
    "companies_processed",
    "sources_processed",
    "jobs_discovered",
    "jobs_inserted",
    "jobs_updated",
    "jobs_failed",
)


def _counter() -> Mapped[int]:
    return mapped_column(Integer, server_default=text("0"), default=0)


class JobDiscoveryRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One execution of the discovery pipeline. ``updated_at`` is kept because a run
    row is updated while it progresses."""

    __tablename__ = "job_discovery_runs"

    run_type: Mapped[DiscoveryRunType] = mapped_column(
        str_enum(DiscoveryRunType, "discovery_run_type")
    )
    status: Mapped[RunStatus] = mapped_column(
        str_enum(RunStatus, "run_status"),
        server_default=RunStatus.RUNNING.value,
        default=RunStatus.RUNNING,
    )
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    completed_at: Mapped[datetime | None]
    companies_processed: Mapped[int] = _counter()
    sources_processed: Mapped[int] = _counter()
    jobs_discovered: Mapped[int] = _counter()
    jobs_inserted: Mapped[int] = _counter()
    jobs_updated: Mapped[int] = _counter()
    jobs_failed: Mapped[int] = _counter()
    error_summary: Mapped[str | None] = mapped_column(Text)
    # "metadata" is reserved on declarative classes; the column keeps the name.
    run_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", server_default=text("'{}'::jsonb"), default=dict
    )

    history_entries: Mapped[list[JobSourceHistory]] = relationship(back_populates="discovery_run")

    @validates("error_summary")
    def _redact_error(self, _key: str, value: str | None) -> str | None:
        return redact(value) if value else value

    __table_args__ = (
        CheckConstraint(
            " AND ".join(f"{c} >= 0" for c in _COUNTERS), name="counters_non_negative"
        ),
        CheckConstraint(
            "completed_at IS NULL OR completed_at >= started_at", name="completed_after_started"
        ),
        CheckConstraint("jsonb_typeof(metadata) = 'object'", name="metadata_is_object"),
        Index("ix_job_discovery_runs_status_started_at", "status", text("started_at DESC")),
        Index("ix_job_discovery_runs_started_at", text("started_at DESC")),
    )


class JobSourceHistory(BigIntPrimaryKeyMixin, CreatedAtMixin, Base):
    """Append-only log of changes detected for a job (BIGINT key: high volume)."""

    __tablename__ = "job_source_history"

    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("jobs.id", ondelete="RESTRICT"))
    discovery_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("job_discovery_runs.id", ondelete="SET NULL"), index=True
    )
    change_type: Mapped[JobChangeType] = mapped_column(str_enum(JobChangeType, "job_change_type"))
    previous_values: Mapped[dict[str, Any] | None]
    new_values: Mapped[dict[str, Any] | None]
    content_hash: Mapped[str | None] = mapped_column(String(64))
    discovered_at: Mapped[datetime] = mapped_column(server_default=func.now())

    job: Mapped[Job] = relationship(back_populates="history")
    discovery_run: Mapped[JobDiscoveryRun | None] = relationship(back_populates="history_entries")

    __table_args__ = (
        CheckConstraint(
            "previous_values IS NULL OR jsonb_typeof(previous_values) = 'object'",
            name="previous_values_is_object",
        ),
        CheckConstraint(
            "new_values IS NULL OR jsonb_typeof(new_values) = 'object'",
            name="new_values_is_object",
        ),
        Index("ix_job_source_history_job_id_discovered_at", "job_id", "discovered_at"),
    )
