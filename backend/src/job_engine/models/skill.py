"""Skill master."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from job_engine.database.base import Base
from job_engine.models.enums import SkillCategory, str_enum
from job_engine.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from job_engine.models.candidate import CandidateSkill
    from job_engine.models.job import JobSkill


class Skill(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Reusable skill. ``normalized_name`` (see ``utils.text.normalize_name``) is unique."""

    __tablename__ = "skills"

    name: Mapped[str] = mapped_column(String(150))
    normalized_name: Mapped[str] = mapped_column(String(150), unique=True)
    category: Mapped[SkillCategory] = mapped_column(
        str_enum(SkillCategory, "skill_category"),
        server_default=SkillCategory.OTHER.value,
        default=SkillCategory.OTHER,
    )
    description: Mapped[str | None] = mapped_column(Text)

    candidate_skills: Mapped[list[CandidateSkill]] = relationship(back_populates="skill")
    job_skills: Mapped[list[JobSkill]] = relationship(back_populates="skill")

    __table_args__ = (
        CheckConstraint("length(btrim(name)) > 0", name="name_not_blank"),
        CheckConstraint("length(normalized_name) > 0", name="normalized_name_not_blank"),
    )
