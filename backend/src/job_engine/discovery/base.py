"""Company discovery source interface.

A discovery source turns some public or user-provided list into
``CompanyCandidate`` objects. It never writes to the database and never
collects job listings; ``services/company_discovery.py`` validates, de-duplicates
and stores candidates with provenance and a review status.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

from job_engine.http_client import HttpClient
from job_engine.models.enums import DiscoverySource


class CompanyCandidate(BaseModel):
    """A company as reported by one source. Missing values stay ``None``."""

    model_config = ConfigDict(frozen=True, str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=255)
    website_url: str | None = Field(default=None, max_length=500)
    careers_url: str | None = Field(default=None, max_length=1000)
    description: str | None = Field(default=None, max_length=5000)
    industry: str | None = Field(default=None, max_length=150)
    company_size: str | None = Field(default=None, max_length=50)
    headquarters_location: str | None = Field(default=None, max_length=255)
    country: str | None = Field(default=None, max_length=100)
    source_reference: str = Field(min_length=1, max_length=1000)  # row / entry / URL
    raw_data: dict[str, Any] = Field(default_factory=dict)

    @field_validator("website_url", "careers_url", "description", "industry", "company_size",
                     "headquarters_location", "country", mode="before")
    @classmethod
    def _blank_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = " ".join(value.split()) if "\n" not in value else value.strip()
            return value or None
        return value


@dataclass
class CandidateBatch:
    candidates: list[CompanyCandidate] = field(default_factory=list)
    rejected: list[dict[str, str]] = field(default_factory=list)  # {"reference", "reason"}
    truncated: bool = False  # more entries existed than the limit allowed


class DiscoverySourceAdapter(ABC):
    key: ClassVar[str]
    title: ClassVar[str]
    url: ClassVar[str]  # where the data comes from (shown in provenance)
    discovery_source: ClassVar[DiscoverySource] = DiscoverySource.PUBLIC_DIRECTORY
    notes: ClassVar[str] = ""

    @abstractmethod
    def fetch(self, client: HttpClient) -> str: ...

    @abstractmethod
    def parse(self, text: str, limit: int) -> CandidateBatch: ...

    def discover(self, client: HttpClient, limit: int) -> CandidateBatch:
        return self.parse(self.fetch(client), limit)

    def describe(self) -> dict[str, str]:
        return {"key": self.key, "title": self.title, "url": self.url,
                "discovery_source": self.discovery_source.value, "notes": self.notes}
