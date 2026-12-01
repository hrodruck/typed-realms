"""Unit tests for OpenRouterClient using mocked transport."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from core.llm import OpenRouterClient


def _make_mock_transport(response_json: dict[str, Any], status_code: int = 200) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, json=response_json)

    return httpx.MockTransport(handler)


def test_openrouter_client_defaults(monkeypatch):
    monkeypatch.delenv("OPEN_ROUTER_MODEL", raising=False)
    monkeypatch.delenv("OPEN_ROUTER_REASONING_EFFORT", raising=False)
    client = OpenRouterClient(api_key="test-key", api_url="https://example.invalid")
    assert client.timeout == 90.0
    assert client.default_model == "inception/mercury-3"
    assert client.reasoning_effort == "instant"
    assert client.api_url == "https://example.invalid"


def test_openrouter_client_reads_env_model(monkeypatch):
    monkeypatch.setenv("OPEN_ROUTER_MODEL", "inception/other-model")
    client = OpenRouterClient(api_key="test-key", api_url="https://example.invalid")
    assert client.default_model == "inception/other-model"


def test_openrouter_client_raises_on_missing_key(monkeypatch):
    monkeypatch.delenv("OPEN_ROUTER_API_KEY", raising=False)

    with pytest.raises(ValueError, match="OPEN_ROUTER_API_KEY"):
        OpenRouterClient(api_key=None)


@pytest.mark.asyncio
async def test_openrouter_client_sends_model_and_bearer(monkeypatch):
    monkeypatch.delenv("OPEN_ROUTER_MODEL", raising=False)
    monkeypatch.delenv("OPEN_ROUTER_REASONING_EFFORT", raising=False)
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
    client = OpenRouterClient(
        api_key="test-key-123",
        api_url="https://example.invalid/v1",
        timeout=5.0,
    )
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    await client.generate("test prompt")
    assert captured["body"]["model"] == "inception/mercury-3"
    assert captured["body"]["reasoning_effort"] == "instant"
    assert captured["body"]["messages"] == [{"role": "user", "content": "test prompt"}]
    assert captured["authorization"] == "Bearer test-key-123"
    assert captured["url"].endswith("/chat/completions")
    await client.close()


@pytest.mark.asyncio
async def test_openrouter_client_success_choices_shape():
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
    client = OpenRouterClient(
        api_url="https://example.invalid/v1",
        api_key="test-key-123",
        timeout=5.0,
    )
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)

    response = await client.generate("Look around the room")
    assert "glowing fountain" in response
    await client.close()


@pytest.mark.asyncio
async def test_openrouter_client_http_error_is_propagated():
    error_transport = _make_mock_transport({"error": "bad request"}, status_code=400)

    client = OpenRouterClient(api_key="test-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=error_transport, timeout=5.0)

    with pytest.raises(httpx.HTTPStatusError):
        await client.generate("will fail")

    await client.close()


@pytest.mark.asyncio
async def test_openrouter_retries_transient_then_succeeds():
    call_count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        call_count["n"] += 1
        if call_count["n"] == 1:
            return httpx.Response(503, json={"error": "temporarily unavailable"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "recovered response"}}]})

    transport = httpx.MockTransport(handler)
    client = OpenRouterClient(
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
async def test_openrouter_no_retry_on_4xx_auth():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(401, json={"error": "unauthorized"})

    transport = httpx.MockTransport(handler)
    client = OpenRouterClient(api_key="bad-key", api_url="https://example.invalid")
    client._client = httpx.AsyncClient(transport=transport, timeout=5.0)
    client.max_retries = 3

    with pytest.raises(httpx.HTTPStatusError) as exc:
        await client.generate("secret stuff")

    assert exc.value.response.status_code == 401
    assert calls["n"] == 1

    await client.close()


async def _ember_body(monkeypatch, effort: str | None, model: str = "meta/muse-ember") -> dict[str, Any]:
    if effort is None:
        monkeypatch.delenv("OPEN_ROUTER_REASONING_EFFORT", raising=False)
    else:
        monkeypatch.setenv("OPEN_ROUTER_REASONING_EFFORT", effort)
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = OpenRouterClient(api_key="k", api_url="https://example.invalid/v1", default_model=model)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)
    await client.generate("p")
    await client.close()
    return captured["body"]


@pytest.mark.asyncio
async def test_openrouter_muse_ember_uses_unified_reasoning_effort(monkeypatch):
    body = await _ember_body(monkeypatch, None)
    assert body["model"] == "meta/muse-ember"
    assert body["reasoning"] == {"effort": "low"}
    assert "reasoning_effort" not in body
    assert (await _ember_body(monkeypatch, "max"))["reasoning"] == {"effort": "max"}
    assert (await _ember_body(monkeypatch, "instant"))["reasoning"] == {"effort": "minimal"}
    assert (await _ember_body(monkeypatch, "turbo"))["reasoning"] == {"effort": "low"}


@pytest.mark.asyncio
async def test_openrouter_mercury_still_sends_reasoning_effort(monkeypatch):
    body = await _ember_body(monkeypatch, "instant", model="inception/mercury-3")
    assert body["reasoning_effort"] == "instant"
    assert "reasoning" not in body
