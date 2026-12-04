"""Common ATS adapter interface.

An adapter knows one provider's *public, read-only* job-board endpoint: how to
build its URL from a board identifier and how to parse the response into
``CollectedJob`` DTOs. Fetching, persistence and run history live elsewhere.
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar

from pydantic import ValidationError

from job_engine.http_client import HttpClient
from job_engine.schemas.collected_job import CollectedJob

logger = logging.getLogger(__name__)


class PayloadError(Exception):
    """The provider response does not have the expected structure."""


@dataclass
class ParseResult:
    jobs: list[CollectedJob] = field(default_factory=list)
    skipped: int = 0  # individual postings that could not be parsed
    errors: list[str] = field(default_factory=list)  # first few reasons, for logs
    # False when the provider response is known to be truncated (paging/detail caps):
    # absences from an incomplete list must never count towards closing jobs.
    complete: bool = True


class AtsAdapter(ABC):
    #: ``ats_providers.normalized_name`` this adapter serves.
    provider_key: ClassVar[str]
    #: "supported" | "partial" | "unsupported" (see docs/ats-integrations.md)
    support_level: ClassVar[str] = "supported"

    @abstractmethod
    def build_url(self, board_identifier: str) -> str: ...

    @abstractmethod
    def extract_postings(self, payload: Any) -> list[dict[str, Any]]:
        """Return the list of raw posting objects; raise ``PayloadError`` if the
        overall structure is wrong."""

    @abstractmethod
    def parse_posting(self, posting: dict[str, Any]) -> CollectedJob | None:
        """Map one posting; return ``None`` to skip deliberately (e.g. unlisted)."""

    def fetch(self, client: HttpClient, board_identifier: str) -> Any:
        return client.get_json(self.build_url(board_identifier))

    def parse(self, payload: Any) -> ParseResult:
        result = ParseResult()
        for posting in self.extract_postings(payload):
            if not isinstance(posting, dict):
                result.skipped += 1
                continue
            try:
                job = self.parse_posting(posting)
            except (KeyError, TypeError, ValueError, ValidationError) as exc:
                result.skipped += 1
                if len(result.errors) < 5:
                    result.errors.append(f"{type(exc).__name__}: {str(exc)[:200]}")
                continue
            if job is not None:
                result.jobs.append(job)
        return result

    def collect(self, client: HttpClient, board_identifier: str) -> ParseResult:
        return self.parse(self.fetch(client, board_identifier))


def require_list(payload: Any, key: str | None, provider: str) -> list[Any]:
    if key is not None:
        if not isinstance(payload, dict):
            raise PayloadError(f"{provider}: expected an object, got {type(payload).__name__}")
        value = payload.get(key)
    else:
        value = payload
    if not isinstance(value, list):
        where = f"'{key}'" if key else "top level"
        raise PayloadError(f"{provider}: expected a list at {where}, got {type(value).__name__}")
    return value


class UnsupportedProviderError(Exception):
    """The provider has no permitted, stable public interface we can use."""


_SUBDOMAIN = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_HOSTNAME = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def subdomain(identifier: str, provider: str) -> str:
    """Validate a tenant subdomain so it cannot redirect requests elsewhere."""
    value = identifier.strip().lower()
    if not _SUBDOMAIN.match(value):
        raise PayloadError(f"{provider}: invalid board identifier '{identifier[:80]}'")
    return value


def hostname_with_suffix(identifier: str, suffixes: tuple[str, ...], provider: str) -> str:
    value = identifier.strip().lower()
    if not _HOSTNAME.match(value) or not value.endswith(suffixes):
        raise PayloadError(f"{provider}: host '{identifier[:80]}' must end with {suffixes}")
    return value


def text_or_none(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None
