"""Generated Excel reports and their email deliveries (M11)."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import BigInteger, CheckConstraint, Date, ForeignKey, Index, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from job_engine.database.base import Base
from job_engine.models.enums import DeliveryStatus, ReportStatus, str_enum
from job_engine.models.mixins import CreatedAtMixin, TimestampMixin, UUIDPrimaryKeyMixin
from job_engine.utils.logger import redact

if TYPE_CHECKING:
    from job_engine.models.candidate import CandidateProfile


class Report(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One generated workbook. Files are never overwritten; a failed generation is
    recorded too (``status=failed`` with the error, no file)."""

    __tablename__ = "reports"

    report_type: Mapped[str] = mapped_column(String(50), server_default="daily", default="daily")
    report_date: Mapped[date] = mapped_column(Date)  # local calendar date (reports.timezone)
    candidate_profile_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("candidate_profiles.id", ondelete="RESTRICT"), index=True
    )
    status: Mapped[ReportStatus] = mapped_column(str_enum(ReportStatus, "report_status"))
    file_path: Mapped[str | None] = mapped_column(Text)  # relative to the project root
    file_size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sheet_rows: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"), default=dict)
    summary: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"), default=dict)
    error_message: Mapped[str | None] = mapped_column(Text)
    generated_at: Mapped[datetime]

    candidate_profile: Mapped[CandidateProfile | None] = relationship()
    deliveries: Mapped[list[ReportDelivery]] = relationship(
        back_populates="report", order_by="ReportDelivery.attempted_at"
    )

    @validates("error_message")
    def _redact_error(self, _key: str, value: str | None) -> str | None:
        return redact(value)[:4000] if value else value

    __table_args__ = (
        CheckConstraint("jsonb_typeof(sheet_rows) = 'object'", name="sheet_rows_is_object"),
        CheckConstraint("jsonb_typeof(summary) = 'object'", name="summary_is_object"),
        CheckConstraint("file_size_bytes IS NULL OR file_size_bytes >= 0", name="file_size_non_negative"),
        CheckConstraint("status <> 'generated' OR file_path IS NOT NULL", name="generated_has_file"),
        Index("ix_reports_type_date", "report_type", text("report_date DESC")),
    )


class ReportDelivery(UUIDPrimaryKeyMixin, CreatedAtMixin, Base):
    """One email delivery attempt (append-only). Recipients are the user's own
    configured addresses; credentials are never stored."""

    __tablename__ = "report_deliveries"

    report_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("reports.id", ondelete="RESTRICT")
    )  # NULL for a test email; indexed by ix_report_deliveries_report_status
    channel: Mapped[str] = mapped_column(String(20), server_default="email", default="email")
    kind: Mapped[str] = mapped_column(String(20), server_default="report", default="report")  # report | test
    status: Mapped[DeliveryStatus] = mapped_column(str_enum(DeliveryStatus, "delivery_status"))
    recipients: Mapped[list[Any]] = mapped_column(server_default=text("'[]'::jsonb"), default=list)
    subject: Mapped[str | None] = mapped_column(String(300))
    forced: Mapped[bool] = mapped_column(server_default=text("false"), default=False)
    attachment_included: Mapped[bool] = mapped_column(server_default=text("false"), default=False)
    attachment_size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    error_message: Mapped[str | None] = mapped_column(Text)
    attempted_at: Mapped[datetime]
    completed_at: Mapped[datetime | None]

    report: Mapped[Report | None] = relationship(back_populates="deliveries")

    @validates("error_message")
    def _redact_error(self, _key: str, value: str | None) -> str | None:
        return redact(value)[:4000] if value else value

    __table_args__ = (
        CheckConstraint("jsonb_typeof(recipients) = 'array'", name="recipients_is_array"),
        CheckConstraint("kind IN ('report', 'test')", name="kind_valid"),
        CheckConstraint("kind = 'test' OR report_id IS NOT NULL", name="report_delivery_has_report"),
        CheckConstraint("completed_at IS NULL OR completed_at >= attempted_at", name="completed_after_attempted"),
        Index("ix_report_deliveries_report_status", "report_id", "status"),
    )
