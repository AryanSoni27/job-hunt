from __future__ import annotations

import pytest
import requests

from job_engine.config.settings import HttpConfig
from job_engine.http_client import (
    AccessDeniedError,
    HttpClient,
    InvalidResponseError,
    NetworkError,
    NotFoundError,
    RateLimitedError,
    ResponseTooLargeError,
    ServerError,
    safe_url,
)
from tests.helpers import FakeTransport, make_client

URL = "https://api.example.test/board?token=secret"


def test_json_success_and_user_agent():
    client, transport, _ = make_client(FakeTransport({URL: [(200, {"ok": True})]}),
                                       user_agent="TestAgent/1.0")
    assert client.get_json(URL) == {"ok": True}
    assert transport.calls[0].headers["User-Agent"] == "TestAgent/1.0"
    assert transport.calls[0].headers["Accept"] == "application/json"


def test_404_not_retried():
    client, transport, sleeps = make_client(FakeTransport({URL: [(404, "nope")]}))
    with pytest.raises(NotFoundError):
        client.get(URL)
    assert len(transport.calls) == 1 and sleeps == []


def test_403_is_access_denied_not_retried():
    client, transport, _ = make_client(FakeTransport({URL: [(403, "denied")]}))
    with pytest.raises(AccessDeniedError):
        client.get(URL)
    assert len(transport.calls) == 1


def test_429_honours_retry_after_then_succeeds():
    client, transport, sleeps = make_client(
        FakeTransport({URL: [(429, "slow down", {"Retry-After": "7"}), (200, {"ok": 1})]})
    )
    assert client.get_json(URL) == {"ok": 1}
    assert sleeps == [7.0]
    assert len(transport.calls) == 2


def test_5xx_retried_with_exponential_backoff_then_raises():
    client, transport, sleeps = make_client(FakeTransport({URL: [(503, "down")]}),
                                            max_retries=3, backoff_seconds=2)
    with pytest.raises(ServerError):
        client.get(URL)
    assert sleeps == [2, 4, 8]
    assert len(transport.calls) == 4


def test_backoff_capped():
    client, _, sleeps = make_client(FakeTransport({URL: [(500, "x")]}),
                                    max_retries=3, backoff_seconds=10, max_backoff_seconds=15)
    with pytest.raises(ServerError):
        client.get(URL)
    assert sleeps == [10, 15, 15]


def test_network_error_retried():
    client, transport, _ = make_client(
        FakeTransport({URL: [(0, requests.ConnectionError("boom")), (200, {"ok": 1})]})
    )
    assert client.get_json(URL) == {"ok": 1}
    assert len(transport.calls) == 2


def test_network_error_exhausts_retries():
    client, _, _ = make_client(FakeTransport({URL: [(0, requests.Timeout("t"))]}), max_retries=1)
    with pytest.raises(NetworkError, match="Timeout"):
        client.get(URL)


def test_malformed_json():
    client, _, _ = make_client(FakeTransport({URL: [(200, b"{not json")]}))
    with pytest.raises(InvalidResponseError, match="Malformed JSON"):
        client.get_json(URL)


def test_response_size_limit_streamed():
    client, _, _ = make_client(FakeTransport({URL: [(200, b"x" * 5000)]}), max_response_bytes=1000)
    with pytest.raises(ResponseTooLargeError):
        client.get(URL)


def test_declared_content_length_over_limit():
    client, _, _ = make_client(
        FakeTransport({URL: [(200, b"small", {"Content-Length": "999999"})]}),
        max_response_bytes=1000,
    )
    with pytest.raises(ResponseTooLargeError, match="declares"):
        client.get(URL)


def test_per_host_rate_limit():
    transport = FakeTransport({"https://": [(200, {"ok": 1})]})
    session = requests.Session()
    session.mount("https://", transport)
    sleeps: list[float] = []
    now = [100.0]
    client = HttpClient(HttpConfig(per_host_delay_seconds=2.0), session=session,
                        sleep=sleeps.append, clock=lambda: now[0])
    client.get("https://a.test/1")
    client.get("https://a.test/2")      # same host, no time passed -> waits 2s
    client.get("https://b.test/1")      # other host -> no wait
    assert sleeps == [2.0]


def test_error_messages_never_include_query_string():
    client, _, _ = make_client(FakeTransport({URL: [(404, "")]}))
    with pytest.raises(NotFoundError) as exc_info:
        client.get(URL)
    assert "secret" not in str(exc_info.value)
    assert safe_url(URL) == "https://api.example.test/board"


def test_rate_limited_error_is_retryable():
    assert RateLimitedError.retryable and ServerError.retryable and NetworkError.retryable
    assert not NotFoundError.retryable
