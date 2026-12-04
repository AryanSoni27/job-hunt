"""ATS provider registry (reference data, seeded)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import Boolean, CheckConstraint, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from job_engine.database.base import Base
from job_engine.models.enums import AtsProviderType, str_enum
from job_engine.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from job_engine.models.company import CompanyCareerSource


class AtsProvider(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A supported ATS/HRIS platform. Deactivated via ``is_active``, never deleted
    while career sources reference it (FK RESTRICT)."""

    __tablename__ = "ats_providers"

    name: Mapped[str] = mapped_column(String(100), unique=True)
    normalized_name: Mapped[str] = mapped_column(String(100), unique=True)
    provider_type: Mapped[AtsProviderType] = mapped_column(
        str_enum(AtsProviderType, "ats_provider_type"),
        server_default=AtsProviderType.ATS.value,
        default=AtsProviderType.ATS,
    )
    base_url: Mapped[str | None] = mapped_column(String(500))
    documentation_url: Mapped[str | None] = mapped_column(String(500))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"), default=True)

    career_sources: Mapped[list[CompanyCareerSource]] = relationship(
        back_populates="ats_provider"
    )

    __table_args__ = (
        CheckConstraint("length(btrim(name)) > 0", name="name_not_blank"),
        CheckConstraint("length(normalized_name) > 0", name="normalized_name_not_blank"),
    )
