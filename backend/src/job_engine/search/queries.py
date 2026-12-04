"""Focused query generation for the target roles and locations.

Every query quotes the role, adds a location/remote/visa qualifier and either a
careers keyword or an ATS ``site:`` filter, so results are careers pages and job
boards rather than generic articles. Broad roles ("Software Engineer") are
paired with the focus term ("Java").
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from job_engine.config.settings import SearchConfig

INDIA_REGION = "in-en"
WORLD_REGION = "wt-wt"


@dataclass(frozen=True)
class QueryPlan:
    text: str
    region: str
    priority: int  # lower runs first
    tags: dict[str, Any] = field(default_factory=dict, compare=False, hash=False)


def role_phrase(role: str, config: SearchConfig) -> str:
    phrase = f'"{role}"'
    if role in config.broad_roles and config.focus_term.casefold() not in role.casefold():
        phrase += f" {config.focus_term}"
    return phrase


def generate_queries(config: SearchConfig) -> list[QueryPlan]:
    plans: dict[tuple[str, str], QueryPlan] = {}

    def add(text: str, region: str, priority: int, **tags: Any) -> None:
        text = " ".join(text.split())
        plans.setdefault((text, region), QueryPlan(text, region, priority, tags))

    # priority = slot * 100 + role index, so consecutive runs rotate across all
    # roles before moving to the next location/template (Pune and ATS boards first).
    for role_index, role in enumerate(config.roles):
        phrase = role_phrase(role, config)
        slot = 0

        def next_priority() -> int:
            nonlocal slot
            slot += 1
            return slot * 100 + role_index

        locations = list(config.india_locations)
        if locations:  # primary location (Pune) first
            add(f"{phrase} {locations[0]} careers", INDIA_REGION, next_priority(),
                kind="careers", role=role, location=locations[0])
        for site in config.ats_sites:
            for location in config.ats_site_locations:
                add(f"site:{site} {phrase} {location}", INDIA_REGION, next_priority(),
                    kind="ats_site", role=role, location=location, site=site)
        add(f'{phrase} "remote" worldwide careers', WORLD_REGION, next_priority(),
            kind="careers", role=role, location="remote")
        add(f'{phrase} "visa sponsorship" careers', WORLD_REGION, next_priority(),
            kind="careers", role=role, location="international_visa")
        for site in config.ats_sites:
            add(f"site:{site} {phrase} remote", WORLD_REGION, next_priority(),
                kind="ats_site", role=role, location="remote", site=site)
        for location in locations[1:]:
            add(f"{phrase} {location} careers", INDIA_REGION, next_priority(),
                kind="careers", role=role, location=location)
    return sorted(plans.values(), key=lambda p: (p.priority, p.text))
