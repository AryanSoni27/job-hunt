"""ATS adapters registry, keyed by ``ats_providers.normalized_name``."""

from __future__ import annotations

from job_engine.ats.ashby import AshbyAdapter
from job_engine.ats.base import (
    AtsAdapter,
    ParseResult,
    PayloadError,
    UnsupportedProviderError,
)
from job_engine.ats.greenhouse import GreenhouseAdapter
from job_engine.ats.lever import LeverAdapter
from job_engine.ats.personio import PersonioAdapter
from job_engine.ats.recruitee import RecruiteeAdapter
from job_engine.ats.smartrecruiters import SmartRecruitersAdapter
from job_engine.ats.teamtailor import TeamtailorAdapter
from job_engine.ats.workable import WorkableAdapter
from job_engine.ats.workday import WorkdayAdapter

_ADAPTERS: dict[str, AtsAdapter] = {
    adapter.provider_key: adapter
    for adapter in (
        GreenhouseAdapter(), LeverAdapter(), AshbyAdapter(),
        WorkableAdapter(), RecruiteeAdapter(), PersonioAdapter(), TeamtailorAdapter(),
        WorkdayAdapter(), SmartRecruitersAdapter(),
    )
}


def get_adapter(provider_key: str) -> AtsAdapter | None:
    return _ADAPTERS.get(provider_key)


def is_collectable(provider_key: str) -> bool:
    adapter = _ADAPTERS.get(provider_key)
    return adapter is not None and adapter.support_level != "unsupported"


def supported_providers() -> list[str]:
    """Providers that collection can run (supported or partial)."""
    return sorted(k for k in _ADAPTERS if is_collectable(k))


def provider_support() -> dict[str, str]:
    return {k: a.support_level for k, a in sorted(_ADAPTERS.items())}


__all__ = [
    "AtsAdapter", "ParseResult", "PayloadError", "UnsupportedProviderError",
    "get_adapter", "is_collectable", "provider_support", "supported_providers",
]
