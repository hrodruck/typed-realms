"""Tests for LLM provider selection in core.main."""

from __future__ import annotations

import pytest

import core.main as main_mod


@pytest.mark.parametrize(
    ("provider", "expected_cls_name"),
    [
        ("anthropic", "AnthropicClient"),
        ("xai", "XAIClient"),
        ("mercury", "MercuryClient"),
        ("openrouter", "OpenRouterClient"),
        ("celeris", "CelerisClient"),
    ],
)
def test_create_llm_client_selects_provider(monkeypatch, provider, expected_cls_name):
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")
    monkeypatch.setenv("XAI_API_KEY", "test-xai-key")
    monkeypatch.setenv("MERCURY_API_KEY", "test-mercury-key")
    monkeypatch.setenv("OPEN_ROUTER_API_KEY", "test-openrouter-key")
    monkeypatch.setenv("CELERIS_API_KEY", "test-celeris-key")

    client = main_mod._create_llm_client()
    assert client is not None
    assert client.__class__.__name__ == expected_cls_name


def test_create_llm_client_defaults_to_anthropic(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-anthropic-key")

    client = main_mod._create_llm_client()
    assert client is not None
    assert client.__class__.__name__ == "AnthropicClient"


def test_create_llm_client_returns_none_without_key(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)

    assert main_mod._create_llm_client() is None


def test_llm_key_env_for_provider():
    assert main_mod._llm_key_env_for_provider("anthropic") == "ANTHROPIC_API_KEY"
    assert main_mod._llm_key_env_for_provider("xai") == "XAI_API_KEY"
    assert main_mod._llm_key_env_for_provider("mercury") == "MERCURY_API_KEY"
    assert main_mod._llm_key_env_for_provider("openrouter") == "OPEN_ROUTER_API_KEY"
    assert main_mod._llm_key_env_for_provider("celeris") == "CELERIS_API_KEY"
