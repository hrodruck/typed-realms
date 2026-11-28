"""Unit tests for XAIClient using mocked transport."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from core.llm import XAIClient


def _make_mock_transport(response_json: dict[str, Any], status_code: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=response_json)

    return httpx.MockTransport(handler)


def test_xai_client_default_timeout(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("XAI_REASONING_EFFORT", raising=False)
    client = XAIClient(api_key="test-key", api_url="https://example.invalid")
    assert client.timeout == 120.0
    assert client.default_model == "grok-4.6"
    assert client.reasoning_effort == "low"


def test_xai_client_invalid_reasoning_effort_falls_back_to_low():
    client = XAIClient(
        api_key="test-key",
        api_url="https://example.invalid",
        reasoning_effort="turbo",
    )
    assert client.reasoning_effort == "low"


@pytest.mark.asyncio
async def test_xai_client_sends_reasoning_effort_in_body():
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}}]},
        )

    transport = httpx.MockTransport(handler)
    client = XAIClient(
        api_key="test-key",
        api_url="https://example.invalid/v1",
        reasoning_effort="high",
        timeout=5.0,
    )
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    await client.generate("test prompt")
    assert captured["body"]["reasoning_effort"] == "high"
    await client.close()


@pytest.mark.asyncio
async def test_xai_client_success_choices_shape():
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
    client = XAIClient(
        api_url="https://example.invalid/v1",
        api_key="test-key-123",
        timeout=5.0,
    )
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    response = await client.generate("Look around the room")
    assert "glowing fountain" in response
    await client.close()


@pytest.mark.asyncio
async def test_xai_client_fallback_content_shape():
    mock_data = {"content": "Direct content field response"}

    transport = _make_mock_transport(mock_data)
    client = XAIClient(api_key="test-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    response = await client.generate("test prompt")
    assert response == "Direct content field response"
    await client.close()


def test_xai_client_raises_on_missing_key(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)

    with pytest.raises(ValueError, match="XAI_API_KEY"):
        XAIClient(api_key=None)


@pytest.mark.asyncio
async def test_xai_client_http_error_is_propagated():
    error_transport = _make_mock_transport({"error": "bad request"}, status_code=400)

    client = XAIClient(api_key="test-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=error_transport, timeout=5.0)

    with pytest.raises(httpx.HTTPStatusError):
        await client.generate("will fail")

    await client.close()


@pytest.mark.asyncio
async def test_xai_retries_transient_then_succeeds():
    call_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return httpx.Response(503, json={"error": "temporarily unavailable"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "recovered response"}}]})

    transport = httpx.MockTransport(handler)
    client = XAIClient(
        api_key="test-key",
        api_url="https://example.invalid",
        timeout=5.0,
    )
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)
    client.max_retries = 2
    client.retry_base = 0.0

    resp = await client.generate("hello after transient")
    assert "recovered" in resp
    assert call_count["n"] == 2

    await client.close()


@pytest.mark.asyncio
async def test_xai_no_retry_on_4xx_auth():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    transport = httpx.MockTransport(handler)
    client = XAIClient(api_key="bad-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)
    client.max_retries = 3

    with pytest.raises(httpx.HTTPStatusError) as exc:
        await client.generate("secret stuff")

    assert exc.value.response.status_code == 401
    assert calls["n"] == 1

    await client.close()


@pytest.mark.asyncio
async def test_xai_respects_retry_after_header():
    sleeps: list[float] = []

    async def spy_sleep(d: float):
        sleeps.append(d)

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(asyncio, "sleep", spy_sleep)

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.05"}, json={"error": "rate"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "after rate limit"}}]})

    transport = httpx.MockTransport(handler)
    client = XAIClient(api_key="test-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)
    client.max_retries = 2
    client.retry_base = 0.0

    try:
        resp = await client.generate("rate limited prompt")
        assert "after rate limit" in resp
        assert any(s >= 0.04 for s in sleeps)
    finally:
        monkeypatch.undo()
        await client.close()