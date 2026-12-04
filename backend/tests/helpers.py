"""Shared test helpers: an in-memory HTTP transport and fixture loading."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import requests
from requests.adapters import BaseAdapter
from requests.structures import CaseInsensitiveDict

from job_engine.config.settings import HttpConfig
from job_engine.http_client import HttpClient

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def load_fixture(relative: str) -> Any:
    return json.loads((FIXTURES / relative).read_text(encoding="utf-8"))


def fixture_text(relative: str) -> str:
    return (FIXTURES / relative).read_text(encoding="utf-8")


Reply = tuple[int, Any] | tuple[int, Any, dict[str, str]]


class FakeTransport(BaseAdapter):
    """Routes by URL prefix to a queue of replies (the last reply repeats).

    A reply body may be bytes, str, or any JSON-serializable object.
    An ``Exception`` instance as body is raised instead (network failure).
    """

    def __init__(self, routes: dict[str, list[Reply]] | None = None) -> None:
        super().__init__()
        self.routes: dict[str, list[Reply]] = routes or {}
        self.calls: list[requests.PreparedRequest] = []

    def add(self, prefix: str, *replies: Reply) -> None:
        self.routes[prefix] = list(replies)

    def send(self, request, **kwargs):  # noqa: ANN001
        self.calls.append(request)
        for prefix in sorted(self.routes, key=len, reverse=True):
            if request.url.startswith(prefix):
                queue = self.routes[prefix]
                reply = queue.pop(0) if len(queue) > 1 else queue[0]
                break
        else:
            reply = (404, b"no route")
        status, body, *rest = reply
        headers = rest[0] if rest else {}
        if isinstance(body, Exception):
            raise body
        if isinstance(body, str):
            content = body.encode("utf-8")
        elif isinstance(body, bytes):
            content = body
        else:
            content = json.dumps(body).encode("utf-8")
            headers = {"Content-Type": "application/json", **headers}
        response = requests.Response()
        response.status_code = status
        response.headers = CaseInsensitiveDict(headers)
        response.raw = io.BytesIO(content)
        response.url = request.url
        response.request = request
        response.encoding = "utf-8"
        return response

    def close(self) -> None:
        pass


def make_client(transport: FakeTransport | None = None, **config: Any) -> tuple[HttpClient, FakeTransport, list[float]]:
    """HttpClient wired to a FakeTransport; sleeps are recorded, not performed."""
    transport = transport or FakeTransport()
    session = requests.Session()
    session.mount("https://", transport)
    session.mount("http://", transport)
    sleeps: list[float] = []
    defaults = {"per_host_delay_seconds": 0, "backoff_seconds": 1, "max_retries": 2}
    client = HttpClient(HttpConfig(**{**defaults, **config}), session=session,
                        sleep=sleeps.append)
    return client, transport, sleeps
