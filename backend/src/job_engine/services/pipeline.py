"""Shared post-ingest step for every collector (M8): lifecycle, then dedupe.

Collectors call ``ingest_jobs`` and then ``after_ingest`` in the same transaction,
so ATS collection and the career-page crawler follow identical rules.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from job_engine.config.settings import Settings
from job_engine.models.company import CompanyCareerSource
from job_engine.services.dedupe import Deduplicator
from job_engine.services.job_ingest import IngestStats
from job_engine.services.lifecycle import record_observation


def after_ingest(session: Session, source: CompanyCareerSource, stats: IngestStats, observed_at: datetime,
                 settings: Settings, *, complete: bool, run_id: uuid.UUID | None = None) -> dict[str, Any]:
    """Count absences (only for complete fetches) and check new/changed jobs for
    duplicates within the company. Returns a summary for logs/run metadata."""
    life = record_observation(session, source, set(stats.job_ids), observed_at, settings.lifecycle,
                              complete=complete, run_id=run_id)
    summary: dict[str, Any] = {"lifecycle": life.as_dict()}
    if stats.changed_ids:
        dedupe = Deduplicator(session, settings.dedupe, run_id=run_id).dedupe_company(
            source.company_id, set(stats.changed_ids))
        summary["dedupe"] = dedupe.as_dict()
    return summary
