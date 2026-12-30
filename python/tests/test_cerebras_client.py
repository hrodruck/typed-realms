"""Unit tests for the dedicated Cerebras LLM provider."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

import core.main as main_mod
from core.engine.tick_chain import create_arrival_client
from core.llm import CerebrasClient, create_llm_client, llm_key_env_for_provider


def test_factory_selects_cerebras(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "cerebras")
    monkeypatch.setenv("CEREBRAS_API_KEY", "test-cerebras-key")
    client = create_llm_client()
    assert isinstance(client, CerebrasClient)
    assert client.provider == "cerebras"
    assert llm_key_env_for_provider("cerebras") == "CEREBRAS_API_KEY"


def test_main_create_llm_client_selects_cerebras(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "cerebras")
    monkeypatch.setenv("CEREBRAS_API_KEY", "test-cerebras-key")
    client = main_mod._create_llm_client()
    assert client is not None
    assert client.__class__.__name__ == "CerebrasClient"
    assert main_mod._llm_key_env_for_provider("cerebras") == "CEREBRAS_API_KEY"


def test_tick_arrival_selects_cerebras(monkeypatch):
    monkeypatch.setenv("TICK_ARRIVAL_PROVIDER", "cerebras")
    monkeypatch.setenv("TICK_ARRIVAL_MODEL", "inkling-2-small")
    monkeypatch.setenv("TICK_ARRIVAL_REASONING_EFFORT", "medium")
    monkeypatch.setenv("CEREBRAS_API_KEY", "test-cerebras-key")
    client = create_arrival_client()
    assert isinstance(client, CerebrasClient)
    assert client.default_model == "inkling-2-small"
    assert client.reasoning_effort == "medium"


def test_cerebras_client_defaults(monkeypatch):
    monkeypatch.delenv("CEREBRAS_MODEL", raising=False)
    monkeypatch.delenv("CEREBRAS_API_URL", raising=False)
    monkeypatch.delenv("CEREBRAS_REASONING_EFFORT", raising=False)
    client = CerebrasClient(api_key="test-key")
    assert client.default_model == "inkling-2-small"
    assert client.api_url == "https://api.cerebras.ai/v1"
    assert client.reasoning_effort == "medium"


def test_cerebras_client_reads_env(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_KEY", "env-key")
    monkeypatch.setenv("CEREBRAS_MODEL", "inkling-2-small")
    monkeypatch.setenv("CEREBRAS_REASONING_EFFORT", "medium")
    monkeypatch.setenv("CEREBRAS_API_URL", "https://example.invalid/v1")
    client = CerebrasClient()
    assert client.api_key == "env-key"
    assert client.default_model == "inkling-2-small"
    assert client.reasoning_effort == "medium"
    assert client.api_url == "https://example.invalid/v1"


def test_cerebras_api_url_override(monkeypatch):
    monkeypatch.setenv("CEREBRAS_API_URL", "https://override.example/v1")
    client = CerebrasClient(api_key="test-key")
    assert client.api_url == "https://override.example/v1"
    explicit = CerebrasClient(api_key="test-key", api_url="https://explicit.example/v1")
    assert explicit.api_url == "https://explicit.example/v1"


def test_cerebras_client_raises_on_missing_key(monkeypatch):
    monkeypatch.delenv("CEREBRAS_API_KEY", raising=False)
    with pytest.raises(ValueError, match="CEREBRAS_API_KEY"):
        CerebrasClient(api_key=None)


async def _body_for(monkeypatch, effort: str | None) -> dict[str, Any]:
    if effort is None:
        monkeypatch.delenv("CEREBRAS_REASONING_EFFORT", raising=False)
    else:
        monkeypatch.setenv("CEREBRAS_REASONING_EFFORT", effort)
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("authorization")
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = CerebrasClient(api_key="test-key-123", api_url="https://example.invalid/v1")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)
    await client.generate("test prompt")
    await client.close()
    return captured


@pytest.mark.asyncio
async def test_cerebras_sends_model_bearer_and_default_url_path(monkeypatch):
    monkeypatch.delenv("CEREBRAS_MODEL", raising=False)
    captured = await _body_for(monkeypatch, None)
    assert captured["body"]["model"] == "inkling-2-small"
    assert captured["body"]["reasoning_effort"] == "medium"
    assert captured["body"]["messages"] == [{"role": "user", "content": "test prompt"}]
    assert captured["authorization"] == "Bearer test-key-123"
    assert captured["url"].endswith("/chat/completions")


@pytest.mark.asyncio
async def test_cerebras_reasoning_effort_medium_and_minimal_pass_through(monkeypatch):
    medium = await _body_for(monkeypatch, "medium")
    assert medium["body"]["reasoning_effort"] == "medium"
    minimal = await _body_for(monkeypatch, "minimal")
    assert minimal["body"]["reasoning_effort"] == "minimal"
    assert minimal["body"]["reasoning_effort"] != "instant"


def test_cerebras_max_completion_tokens_default(monkeypatch):
    monkeypatch.delenv("CEREBRAS_MAX_COMPLETION_TOKENS", raising=False)
    client = CerebrasClient(api_key="test-key")
    assert client.max_completion_tokens == 12288
    assert client._body("inkling-2-small", "p")["max_completion_tokens"] == 12288


def test_cerebras_max_completion_tokens_env_and_constructor(monkeypatch):
    monkeypatch.setenv("CEREBRAS_MAX_COMPLETION_TOKENS", "8192")
    assert CerebrasClient(api_key="test-key").max_completion_tokens == 8192
    assert CerebrasClient(api_key="test-key", max_completion_tokens=4096).max_completion_tokens == 4096


@pytest.mark.parametrize("raw", ["0", "none", "NONE"])
def test_cerebras_max_completion_tokens_disabled(monkeypatch, raw):
    monkeypatch.setenv("CEREBRAS_MAX_COMPLETION_TOKENS", raw)
    client = CerebrasClient(api_key="test-key")
    assert client.max_completion_tokens is None
    assert "max_completion_tokens" not in client._body("inkling-2-small", "p")


def test_cerebras_prompt_cache_key_omitted_by_default(monkeypatch):
    client = CerebrasClient(api_key="test-key")
    assert "prompt_cache_key" not in client._body("inkling-2-small", "p")


def test_cerebras_prompt_cache_key_from_scope_and_constructor():
    from core.llm.cerebras_client import prompt_cache_key_scope

    client = CerebrasClient(api_key="test-key")
    with prompt_cache_key_scope("01_treasure_dungeon"):
        assert client._body("inkling-2-small", "p")["prompt_cache_key"] == "01_treasure_dungeon"
    assert "prompt_cache_key" not in client._body("inkling-2-small", "p")
    fixed = CerebrasClient(api_key="test-key", prompt_cache_key="fixed")
    with prompt_cache_key_scope("level"):
        assert fixed._body("inkling-2-small", "p")["prompt_cache_key"] == "fixed"
    long_key = "x" * 2000
    with prompt_cache_key_scope(long_key):
        assert len(client._body("inkling-2-small", "p")["prompt_cache_key"]) == 1024
