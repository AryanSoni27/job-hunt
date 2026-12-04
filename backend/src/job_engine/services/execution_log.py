"""Helper for writing ``system_execution_logs`` rows."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from job_engine.models.enums import ExecutionStatus
from job_engine.models.execution_log import SystemExecutionLog


def record_execution(
    session: Session,
    *,
    component: str,
    operation: str,
    status: ExecutionStatus,
    started_at: datetime,
    records_processed: int | None = None,
    error_message: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> SystemExecutionLog:
    completed = datetime.now(timezone.utc)
    entry = SystemExecutionLog(
        component=component,
        operation=operation,
        status=status,
        started_at=started_at,
        completed_at=completed,
        duration_ms=max(0, int((completed - started_at).total_seconds() * 1000)),
        records_processed=records_processed,
        error_message=error_message[:4000] if error_message else None,
        log_metadata=metadata or {},
    )
    session.add(entry)
    return entry
