"""Tests for the shared LLM provider factory (web core and headless scripts)."""

from __future__ import annotations

import pytest

from core.llm import HEADLESS_DEFAULT_PROVIDER, create_llm_client, llm_key_env_for_provider, llm_provider


@pytest.fixture(autouse=True)
def _keys(monkeypatch):
    for key in ("ANTHROPIC_API_KEY", "XAI_API_KEY", "MERCURY_API_KEY", "OPEN_ROUTER_API_KEY", "CELERIS_API_KEY"):
        monkeypatch.setenv(key, "test-key")
    monkeypatch.delenv("CELERIS_MODEL", raising=False)
    monkeypatch.delenv("CELERIS_API_URL", raising=False)


def test_headless_default_is_celeris_magnus(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    client = create_llm_client(default_provider=HEADLESS_DEFAULT_PROVIDER)
    assert client.__class__.__name__ == "CelerisClient"
    assert client.default_model == "celeris-1-magnus"


def test_server_default_is_still_anthropic(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    assert llm_provider() == "anthropic"
    assert create_llm_client().__class__.__name__ == "AnthropicClient"


def test_llm_provider_env_wins_over_default(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", " XAI ")
    assert llm_provider(HEADLESS_DEFAULT_PROVIDER) == "xai"
    client = create_llm_client(default_provider=HEADLESS_DEFAULT_PROVIDER)
    assert client.__class__.__name__ == "XAIClient"


def test_unknown_provider_raises(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "nope")
    with pytest.raises(ValueError, match="Unsupported LLM_PROVIDER"):
        create_llm_client()


def test_missing_key_raises(monkeypatch):
    monkeypatch.delenv("CELERIS_API_KEY", raising=False)
    with pytest.raises(ValueError):
        create_llm_client(provider="celeris")


def test_key_env_names():
    assert llm_key_env_for_provider("celeris") == "CELERIS_API_KEY"
    assert llm_key_env_for_provider("unknown") == "ANTHROPIC_API_KEY"
