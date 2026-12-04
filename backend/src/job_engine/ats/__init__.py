"""ATS adapters registry, keyed by ``ats_providers.normalized_name``."""

from __future__ import annotations

from job_engine.ats.ashby import AshbyAdapter
from job_engine.ats.base import AtsAdapter, ParseResult, PayloadError
from job_engine.ats.greenhouse import GreenhouseAdapter
from job_engine.ats.lever import LeverAdapter

_ADAPTERS: dict[str, AtsAdapter] = {
    adapter.provider_key: adapter
    for adapter in (GreenhouseAdapter(), LeverAdapter(), AshbyAdapter())
}


def get_adapter(provider_key: str) -> AtsAdapter | None:
    return _ADAPTERS.get(provider_key)


def supported_providers() -> list[str]:
    return sorted(k for k, a in _ADAPTERS.items() if a.support_level != "unsupported")


__all__ = ["AtsAdapter", "ParseResult", "PayloadError", "get_adapter", "supported_providers"]
