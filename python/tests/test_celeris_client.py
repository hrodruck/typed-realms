"""Unit tests for CelerisClient using mocked transport."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from core.llm import CelerisClient


def _make_mock_transport(response_json: dict[str, Any], status_code: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=response_json)

    return httpx.MockTransport(handler)


def test_celeris_client_defaults(monkeypatch):
    monkeypatch.delenv("CELERIS_MODEL", raising=False)
    monkeypatch.delenv("CELERIS_API_URL", raising=False)
    monkeypatch.delenv("CELERIS_TIMEOUT", raising=False)
    client = CelerisClient(api_key="test-key")
    assert client.default_model == "celeris-1-magnus"
    assert client.api_url == "https://inference.celeris.ai/celeris-1-magnus/v1"
    assert client.timeout == 120.0
    assert client._client.timeout is not None
    assert client._client.timeout.read == 120.0
    assert client._client.timeout.connect == 10.0


def test_celeris_timeout_env_overrides_default(monkeypatch):
    monkeypatch.setenv("CELERIS_TIMEOUT", "45")
    client = CelerisClient(api_key="test-key", api_url="https://example.invalid")
    assert client.timeout == 45.0
    assert client._client.timeout is not None
    assert client._client.timeout.read == 45.0


def test_celeris_client_reads_env_model_and_key(monkeypatch):
    monkeypatch.setenv("CELERIS_MODEL", "celeris-other")
    monkeypatch.setenv("CELERIS_API_KEY", "env-key")
    client = CelerisClient(api_url="https://example.invalid")
    assert client.default_model == "celeris-other"
    assert client.api_key == "env-key"


def test_celeris_derives_api_url_from_model(monkeypatch):
    monkeypatch.delenv("CELERIS_API_URL", raising=False)
    client = CelerisClient(api_key="test-key", default_model="celeris-1-magnus")
    assert client.api_url == "https://inference.celeris.ai/celeris-1-magnus/v1"
    client = CelerisClient(api_key="test-key", default_model="celeris-1.1-decision")
    assert client.api_url == "https://inference.celeris.ai/celeris-1-decision/v1"


def test_celeris_explicit_api_url_wins(monkeypatch):
    monkeypatch.setenv("CELERIS_API_URL", "https://example.invalid/v1")
    client = CelerisClient(api_key="test-key", default_model="celeris-1-magnus")
    assert client.api_url == "https://example.invalid/v1"


def test_celeris_client_raises_on_missing_key(monkeypatch):
    monkeypatch.delenv("CELERIS_API_KEY", raising=False)

    with pytest.raises(ValueError, match="CELERIS_API_KEY"):
        CelerisClient(api_key=None)


@pytest.mark.asyncio
async def test_celeris_client_sends_model_and_bearer(monkeypatch):
    monkeypatch.delenv("CELERIS_MODEL", raising=False)
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}}]},
        )

    transport = httpx.MockTransport(handler)
    client = CelerisClient(
        api_key="test-key-123",
        api_url="https://example.invalid/v1",
        timeout=5.0,
    )
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    await client.generate("test prompt")
    assert captured["body"]["model"] == "celeris-1-magnus"
    assert captured["body"]["max_tokens"] == 8192
    assert "reasoning_effort" not in captured["body"]
    assert captured["body"]["messages"] == [{"role": "user", "content": "test prompt"}]
    assert captured["authorization"] == "Bearer test-key-123"
    assert captured["url"].endswith("/chat/completions")
    await client.close()


@pytest.mark.asyncio
async def test_celeris_client_success_choices_shape():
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
    client = CelerisClient(
        api_url="https://example.invalid/v1",
        api_key="test-key-123",
        timeout=5.0,
    )
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    response = await client.generate("Look around the room")
    assert "glowing fountain" in response
    await client.close()


@pytest.mark.asyncio
async def test_celeris_client_fallback_content_shape():
    mock_data = {"content": "Direct content field response"}

    transport = _make_mock_transport(mock_data)
    client = CelerisClient(api_key="test-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    response = await client.generate("test prompt")
    assert response == "Direct content field response"
    await client.close()


@pytest.mark.asyncio
async def test_celeris_client_http_error_is_propagated():
    error_transport = _make_mock_transport({"error": "bad request"}, status_code=400)

    client = CelerisClient(api_key="test-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=error_transport, timeout=5.0)

    with pytest.raises(httpx.HTTPStatusError):
        await client.generate("will fail")

    await client.close()


@pytest.mark.asyncio
async def test_celeris_retries_transient_then_succeeds():
    call_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return httpx.Response(503, json={"error": "temporarily unavailable"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "recovered response"}}]})

    transport = httpx.MockTransport(handler)
    client = CelerisClient(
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
async def test_celeris_no_retry_on_4xx_auth():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    transport = httpx.MockTransport(handler)
    client = CelerisClient(api_key="bad-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)
    client.max_retries = 3

    with pytest.raises(httpx.HTTPStatusError) as exc:
        await client.generate("secret stuff")

    assert exc.value.response.status_code == 401
    assert calls["n"] == 1

    await client.close()
