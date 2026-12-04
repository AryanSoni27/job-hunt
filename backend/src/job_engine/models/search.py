"""Search-engine discovery (M6): queries (cache + refresh policy) and results
(classified leads; never treated as job records)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from job_engine.database.base import Base
from job_engine.models.enums import (
    SearchQueryStatus,
    SearchResolution,
    SearchResultClass,
    str_enum,
)
from job_engine.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from job_engine.utils.logger import redact

if TYPE_CHECKING:
    from job_engine.models.company import Company, CompanyCareerSource


class SearchQuery(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One generated query for one provider/region. ``last_succeeded_at`` and
    ``next_allowed_at`` implement the cache/refresh and failure-cooldown policy."""

    __tablename__ = "search_queries"

    provider: Mapped[str] = mapped_column(String(50))
    query_text: Mapped[str] = mapped_column(String(500))
    region: Mapped[str] = mapped_column(String(20))
    tags: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"), default=dict)
    is_active: Mapped[bool] = mapped_column(server_default=text("true"), default=True)
    last_status: Mapped[SearchQueryStatus | None] = mapped_column(
        str_enum(SearchQueryStatus, "search_query_status"))
    last_run_at: Mapped[datetime | None]
    last_succeeded_at: Mapped[datetime | None]
    next_allowed_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    last_result_count: Mapped[int | None] = mapped_column(Integer)
    run_count: Mapped[int] = mapped_column(Integer, server_default=text("0"), default=0)

    results: Mapped[list[SearchResult]] = relationship(back_populates="search_query")

    @validates("last_error")
    def _redact_error(self, _key: str, value: str | None) -> str | None:
        return redact(value)[:2000] if value else value

    __table_args__ = (
        Index("uq_search_queries_provider_query_region", "provider", "query_text", "region",
              unique=True),
        CheckConstraint("length(btrim(query_text)) > 0", name="query_text_not_blank"),
        CheckConstraint("run_count >= 0", name="run_count_non_negative"),
        CheckConstraint("jsonb_typeof(tags) = 'object'", name="tags_is_object"),
    )


class SearchResult(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A result URL seen for a query. Title/snippet are kept as discovery context
    only; they are never used as job descriptions."""

    __tablename__ = "search_results"

    search_query_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("search_queries.id", ondelete="RESTRICT"), index=True)
    discovery_run_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("job_discovery_runs.id", ondelete="SET NULL"), index=True)
    provider: Mapped[str] = mapped_column(String(50))
    rank: Mapped[int] = mapped_column(Integer)
    url: Mapped[str] = mapped_column(String(2000))
    canonical_url: Mapped[str] = mapped_column(String(1000), index=True)
    title: Mapped[str | None] = mapped_column(String(500))
    snippet: Mapped[str | None] = mapped_column(Text)
    classification: Mapped[SearchResultClass] = mapped_column(
        str_enum(SearchResultClass, "search_result_class"))
    resolution: Mapped[SearchResolution] = mapped_column(
        str_enum(SearchResolution, "search_resolution"))
    company_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("companies.id", ondelete="RESTRICT"), index=True)
    career_source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("company_career_sources.id", ondelete="RESTRICT"), index=True)
    details: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"), default=dict)
    first_seen_at: Mapped[datetime]
    last_seen_at: Mapped[datetime]
    seen_count: Mapped[int] = mapped_column(Integer, server_default=text("1"), default=1)

    search_query: Mapped[SearchQuery] = relationship(back_populates="results")
    company: Mapped[Company | None] = relationship()
    career_source: Mapped[CompanyCareerSource | None] = relationship()

    __table_args__ = (
        Index("uq_search_results_query_url", "search_query_id", "canonical_url", unique=True),
        Index("ix_search_results_classification", "classification"),
        CheckConstraint("rank >= 1", name="rank_positive"),
        CheckConstraint("seen_count >= 1", name="seen_count_positive"),
        CheckConstraint("last_seen_at >= first_seen_at", name="seen_order"),
        CheckConstraint("jsonb_typeof(details) = 'object'", name="details_is_object"),
    )
