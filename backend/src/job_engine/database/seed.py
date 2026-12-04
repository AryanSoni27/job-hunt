"""Idempotent reference-data seed.

Only reference data is seeded: supported ATS providers. Skill categories are a
fixed enum (``SkillCategory``, enforced by a CHECK constraint), so they need no
rows. No companies, jobs, candidates or match results are ever seeded.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from job_engine.models.ats_provider import AtsProvider
from job_engine.models.enums import AtsProviderType
from job_engine.utils.text import normalize_name

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProviderSeed:
    name: str
    provider_type: AtsProviderType
    base_url: str | None
    documentation_url: str | None = None


# Public hosts where each platform serves job boards. Editable reference data.
ATS_PROVIDERS: tuple[ProviderSeed, ...] = (
    ProviderSeed("Greenhouse", AtsProviderType.ATS, "https://boards.greenhouse.io",
                 "https://developers.greenhouse.io/job-board.html"),
    ProviderSeed("Lever", AtsProviderType.ATS, "https://jobs.lever.co",
                 "https://github.com/lever/postings-api"),
    ProviderSeed("Ashby", AtsProviderType.ATS, "https://jobs.ashbyhq.com",
                 "https://developers.ashbyhq.com"),
    ProviderSeed("SmartRecruiters", AtsProviderType.ATS, "https://jobs.smartrecruiters.com",
                 "https://developers.smartrecruiters.com"),
    ProviderSeed("Workday", AtsProviderType.HRIS, "https://www.myworkdayjobs.com"),
    ProviderSeed("Workable", AtsProviderType.ATS, "https://apply.workable.com"),
    ProviderSeed("Recruitee", AtsProviderType.ATS, "https://recruitee.com"),
    ProviderSeed("Personio", AtsProviderType.HRIS, "https://www.personio.com"),
    ProviderSeed("Teamtailor", AtsProviderType.ATS, "https://www.teamtailor.com"),
)


@dataclass(frozen=True)
class SeedResult:
    inserted: int
    total: int


def seed_ats_providers(session: Session) -> SeedResult:
    """Insert missing providers; refresh metadata of existing ones. Safe to re-run.

    Uses ``INSERT ... ON CONFLICT (normalized_name) DO UPDATE``, so concurrent or
    repeated runs never create duplicates. ``is_active`` is left untouched on
    existing rows so a provider disabled locally stays disabled.
    """
    before = session.scalar(select(func.count()).select_from(AtsProvider)) or 0
    rows = [
        {
            "name": p.name,
            "normalized_name": normalize_name(p.name),
            "provider_type": p.provider_type.value,
            "base_url": p.base_url,
            "documentation_url": p.documentation_url,
        }
        for p in ATS_PROVIDERS
    ]
    stmt = insert(AtsProvider).values(rows)
    stmt = stmt.on_conflict_do_update(
        index_elements=[AtsProvider.normalized_name],
        set_={
            "name": stmt.excluded.name,
            "provider_type": stmt.excluded.provider_type,
            "base_url": stmt.excluded.base_url,
            "documentation_url": stmt.excluded.documentation_url,
        },
        # Skip no-op updates so updated_at only moves on real changes.
        where=(
            AtsProvider.name.is_distinct_from(stmt.excluded.name)
            | AtsProvider.provider_type.is_distinct_from(stmt.excluded.provider_type)
            | AtsProvider.base_url.is_distinct_from(stmt.excluded.base_url)
            | AtsProvider.documentation_url.is_distinct_from(stmt.excluded.documentation_url)
        ),
    )
    session.execute(stmt)
    total = session.scalar(select(func.count()).select_from(AtsProvider)) or 0
    result = SeedResult(inserted=total - before, total=total)
    logger.info("ATS providers seeded: %d inserted, %d total", result.inserted, result.total)
    return result


def seed_reference_data(session: Session) -> dict[str, SeedResult]:
    return {"ats_providers": seed_ats_providers(session)}
