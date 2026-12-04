"""Company registry and company career sources."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship, validates

from job_engine.database.base import Base
from job_engine.models.enums import CareerSourceType, DiscoverySource, str_enum
from job_engine.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin
from job_engine.utils.logger import redact

if TYPE_CHECKING:
    from job_engine.models.ats_provider import AtsProvider
    from job_engine.models.job import Job


class Company(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A discovered employer.

    Duplicate prevention:
    - ``website_domain`` (lower-case host, e.g. ``stripe.com``) is unique when present.
    - ``normalized_name`` is unique among companies *without* a domain, so two
      different companies sharing a name can coexist once their domains are known.
    """

    __tablename__ = "companies"

    name: Mapped[str] = mapped_column(String(255))
    normalized_name: Mapped[str] = mapped_column(String(255))
    website_url: Mapped[str | None] = mapped_column(String(500))
    website_domain: Mapped[str | None] = mapped_column(String(255))
    careers_url: Mapped[str | None] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text)
    industry: Mapped[str | None] = mapped_column(String(150))
    company_size: Mapped[str | None] = mapped_column(String(50))  # e.g. "51-200"
    headquarters_location: Mapped[str | None] = mapped_column(String(255))
    country: Mapped[str | None] = mapped_column(String(100))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
    discovery_source: Mapped[DiscoverySource] = mapped_column(
        str_enum(DiscoverySource, "discovery_source"),
        server_default=DiscoverySource.MANUAL.value,
        default=DiscoverySource.MANUAL,
    )

    career_sources: Mapped[list[CompanyCareerSource]] = relationship(back_populates="company")
    jobs: Mapped[list[Job]] = relationship(back_populates="company")

    __table_args__ = (
        CheckConstraint("length(btrim(name)) > 0", name="name_not_blank"),
        CheckConstraint("length(normalized_name) > 0", name="normalized_name_not_blank"),
        CheckConstraint(
            "website_domain IS NULL OR website_domain = lower(website_domain)",
            name="website_domain_lowercase",
        ),
        Index(
            "uq_companies_website_domain",
            "website_domain",
            unique=True,
            postgresql_where=text("website_domain IS NOT NULL"),
        ),
        Index(
            "uq_companies_normalized_name_without_domain",
            "normalized_name",
            unique=True,
            postgresql_where=text("website_domain IS NULL"),
        ),
        Index("ix_companies_normalized_name", "normalized_name"),
    )


class CompanyCareerSource(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Where a company's jobs are fetched from: an ATS board or a custom careers page."""

    __tablename__ = "company_career_sources"

    company_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("companies.id", ondelete="RESTRICT"), index=True
    )
    ats_provider_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("ats_providers.id", ondelete="RESTRICT"), index=True
    )
    source_type: Mapped[CareerSourceType] = mapped_column(
        str_enum(CareerSourceType, "career_source_type")
    )
    source_url: Mapped[str] = mapped_column(String(1000), unique=True)
    board_identifier: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)
    last_checked_at: Mapped[datetime | None]
    last_successful_fetch_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)

    company: Mapped[Company] = relationship(back_populates="career_sources")
    ats_provider: Mapped[AtsProvider | None] = relationship(back_populates="career_sources")
    jobs: Mapped[list[Job]] = relationship(back_populates="career_source")

    @validates("last_error")
    def _redact_error(self, _key: str, value: str | None) -> str | None:
        return redact(value) if value else value

    __table_args__ = (
        CheckConstraint(
            "source_type <> 'ats_board' OR "
            "(ats_provider_id IS NOT NULL AND board_identifier IS NOT NULL)",
            name="ats_board_requires_provider",
        ),
        # One board per provider (e.g. greenhouse/"stripe"), however its URL is written.
        Index(
            "uq_company_career_sources_provider_board",
            "ats_provider_id",
            "board_identifier",
            unique=True,
            postgresql_where=text("ats_provider_id IS NOT NULL AND board_identifier IS NOT NULL"),
        ),
    )
