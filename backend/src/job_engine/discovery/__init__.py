"""Company discovery sources (registry keyed by ``key``)."""

from __future__ import annotations

from job_engine.discovery.base import CandidateBatch, CompanyCandidate, DiscoverySourceAdapter
from job_engine.discovery.github_lists import HiringWithoutWhiteboards

_SOURCES: dict[str, DiscoverySourceAdapter] = {
    source.key: source for source in (HiringWithoutWhiteboards(),)
}


def get_discovery_source(key: str) -> DiscoverySourceAdapter | None:
    return _SOURCES.get(key)


def discovery_sources() -> list[DiscoverySourceAdapter]:
    return [_SOURCES[k] for k in sorted(_SOURCES)]


__all__ = ["CandidateBatch", "CompanyCandidate", "DiscoverySourceAdapter",
           "discovery_sources", "get_discovery_source"]
