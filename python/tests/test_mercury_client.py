"""Unit tests for MercuryClient (real-LLM wrapper) using mocked transport.

These tests run 100% offline. Live mercury-3 calls are exercised via the
Grok Build Tester (Phase D) and manual headless human play.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from core.llm import MercuryClient


def _make_mock_transport(response_json: dict[str, Any], status_code: int = 200) -> httpx.MockTransport:
    """Create a transport that returns a canned JSON response."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=response_json)

    return httpx.MockTransport(handler)


def test_mercury_client_defaults_to_mercury_3_instant(monkeypatch):
    monkeypatch.delenv("MERCURY_MODEL", raising=False)
    monkeypatch.delenv("MERCURY_REASONING_EFFORT", raising=False)
    monkeypatch.delenv("MERCURY_TIMEOUT", raising=False)
    client = MercuryClient(api_key="test-key", api_url="https://example.invalid")
    assert client.default_model == "mercury-3"
    assert client.reasoning_effort == "instant"
    assert client.timeout == 120.0
    assert client._client.timeout is not None
    assert client._client.timeout.read == 120.0
    assert client._client.timeout.connect == 10.0


def test_mercury_timeout_env_overrides_default(monkeypatch):
    monkeypatch.setenv("MERCURY_TIMEOUT", "45")
    client = MercuryClient(api_key="test-key", api_url="https://example.invalid")
    assert client.timeout == 45.0
    assert client._client.timeout is not None
    assert client._client.timeout.read == 45.0


def test_mercury_client_invalid_reasoning_effort_falls_back_to_instant():
    client = MercuryClient(
        api_key="test-key",
        api_url="https://example.invalid",
        reasoning_effort="turbo",
    )
    assert client.reasoning_effort == "instant"


@pytest.mark.asyncio
async def test_mercury_client_sends_model_and_instant_effort(monkeypatch):
    monkeypatch.delenv("MERCURY_MODEL", raising=False)
    monkeypatch.delenv("MERCURY_REASONING_EFFORT", raising=False)
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = MercuryClient(api_key="test-key", api_url="https://example.invalid/v1")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)

    await client.generate("test prompt")
    assert captured["body"]["model"] == "mercury-3"
    assert captured["body"]["reasoning_effort"] == "instant"
    assert captured["body"]["messages"] == [{"role": "user", "content": "test prompt"}]
    await client.close()


@pytest.mark.asyncio
async def test_mercury_client_success_choices_shape():
    """Happy path with the most common OpenAI-compatible response shape."""
    mock_data = {
        "choices": [
            {
                "message": {
                    "content": "You see a glowing fountain. The water is warm."
                }
            }
        ]
    }

    transport = _make_mock_transport(mock_data)
    client = MercuryClient(
        api_url="https://example.invalid/v1",
        api_key="test-key-123",
        timeout=5.0,
    )
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    response = await client.generate("Look around the room")
    assert "glowing fountain" in response
    await client.close()


@pytest.mark.asyncio
async def test_mercury_client_fallback_content_shape():
    """Fallback when the response uses a simple 'content' field."""
    mock_data = {"content": "Direct content field response"}

    transport = _make_mock_transport(mock_data)
    client = MercuryClient(api_key="test-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    response = await client.generate("test prompt")
    assert response == "Direct content field response"
    await client.close()


def test_mercury_client_raises_on_missing_key(monkeypatch):
    """Constructor must fail fast if no API key is available."""
    monkeypatch.delenv("MERCURY_API_KEY", raising=False)

    with pytest.raises(ValueError, match="MERCURY_API_KEY"):
        MercuryClient(api_key=None)


@pytest.mark.asyncio
async def test_mercury_client_http_error_is_propagated():
    """HTTP errors (4xx/5xx) should be raised after logging attempt."""
    error_transport = _make_mock_transport({"error": "bad request"}, status_code=400)

    client = MercuryClient(api_key="test-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=error_transport, timeout=5.0)

    with pytest.raises(httpx.HTTPStatusError):
        await client.generate("will fail")

    await client.close()


@pytest.mark.asyncio
async def test_mercury_client_close_is_safe():
    """close() should not explode even on a fresh client."""
    client = MercuryClient(api_key="test-key", api_url="https://example.invalid")
    # Should not raise
    await client.close()


# ------------------------------------------------------------------
# Final-phase retry resilience tests (using MockTransport + exceptions)
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_mercury_retries_transient_then_succeeds():
    """One transient failure followed by success should retry and return content."""
    call_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            # Simulate a transient server error
            return httpx.Response(503, json={"error": "temporarily unavailable"})
        # Success on retry
        return httpx.Response(200, json={"choices": [{"message": {"content": "recovered response"}}]})

    transport = httpx.MockTransport(handler)
    client = MercuryClient(
        api_key="test-key",
        api_url="https://example.invalid",
        timeout=5.0,
    )
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    # Force fast retries
    client.max_retries = 2
    client.retry_base = 0.0

    resp = await client.generate("hello after transient")
    assert "recovered" in resp
    assert call_count["n"] == 2

    await client.close()


@pytest.mark.asyncio
async def test_mercury_no_retry_on_4xx_auth():
    """Auth (401) and other 4xx should not retry; error propagates immediately."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    transport = httpx.MockTransport(handler)
    client = MercuryClient(api_key="bad-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)
    client.max_retries = 3  # even if high, should not use

    with pytest.raises(httpx.HTTPStatusError) as exc:
        await client.generate("secret stuff")

    assert exc.value.response.status_code == 401
    assert calls["n"] == 1  # no retries

    await client.close()


@pytest.mark.asyncio
async def test_mercury_respects_retry_after_header():
    """On 429 with Retry-After, the client should at least sleep that long (we spy sleep)."""
    sleeps: list[float] = []

    async def spy_sleep(d: float):
        sleeps.append(d)

    # Patch at module where asyncio.sleep is called inside generate
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(asyncio, "sleep", spy_sleep)

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.05"}, json={"error": "rate"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "after rate limit"}}]})

    transport = httpx.MockTransport(handler)
    client = MercuryClient(api_key="test-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)
    client.max_retries = 2
    client.retry_base = 0.0

    try:
        resp = await client.generate("rate limited prompt")
        assert "after rate limit" in resp
        # We should have slept at least the header value (plus jitter tolerance)
        assert any(s >= 0.04 for s in sleeps)
    finally:
        monkeypatch.undo()
        await client.close()
