"""Shared helpers for XML/RSS-based adapters.

ElementTree does not resolve external entities, and the bundled expat limits
entity expansion; responses are also size-capped by the HTTP client.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from typing import Any

from job_engine.ats.base import PayloadError
from job_engine.http_client import HttpClient


def fetch_xml(client: HttpClient, url: str, provider: str) -> ET.Element:
    response = client.get(url, headers={"Accept": "application/xml, text/xml, application/rss+xml"})
    return parse_xml(response.content, provider)


def parse_xml(content: bytes | str, provider: str) -> ET.Element:
    if isinstance(content, str):
        content = content.encode("utf-8")
    if b"<!DOCTYPE" in content[:2048] and b"<!ENTITY" in content:
        raise PayloadError(f"{provider}: XML with entity declarations is refused")
    try:
        return ET.fromstring(content)
    except ET.ParseError as exc:
        raise PayloadError(f"{provider}: malformed XML ({exc})") from None


def child_text(element: ET.Element, tag: str) -> str | None:
    found = element.find(tag)
    if found is None or found.text is None:
        return None
    text = found.text.strip()
    return text or None


def require_root(payload: Any, tag: str, provider: str) -> ET.Element:
    if not isinstance(payload, ET.Element) or payload.tag != tag:
        got = payload.tag if isinstance(payload, ET.Element) else type(payload).__name__
        raise PayloadError(f"{provider}: expected <{tag}> root, got {got}")
    return payload
