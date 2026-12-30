"""Pick the game-simulator LLM client from LLM_PROVIDER.

Shared by the FastAPI core and the headless scripts so both follow the same setting.
"""

from __future__ import annotations

import os
from typing import Any

from .anthropic_client import AnthropicClient
from .base import BaseLLMClient
from .celeris_client import CelerisClient
from .cerebras_client import CerebrasClient
from .mercury_client import MercuryClient
from .openrouter_client import OpenRouterClient
from .xai_client import XAIClient

# The web core keeps its historical default; headless runs default to Celeris Magnus.
SERVER_DEFAULT_PROVIDER = "anthropic"
HEADLESS_DEFAULT_PROVIDER = "celeris"

_PROVIDERS: dict[str, tuple[type[BaseLLMClient], str]] = {
    "anthropic": (AnthropicClient, "ANTHROPIC_API_KEY"),
    "xai": (XAIClient, "XAI_API_KEY"),
    "mercury": (MercuryClient, "MERCURY_API_KEY"),
    "openrouter": (OpenRouterClient, "OPEN_ROUTER_API_KEY"),
    "celeris": (CelerisClient, "CELERIS_API_KEY"),
    "cerebras": (CerebrasClient, "CEREBRAS_API_KEY"),
}

SUPPORTED_LLM_PROVIDERS = frozenset(_PROVIDERS)

_CLIENT_PROVIDER = {
    "AnthropicClient": "anthropic",
    "XAIClient": "xai",
    "MercuryClient": "mercury",
    "OpenRouterClient": "openrouter",
    "CelerisClient": "celeris",
    "CerebrasClient": "cerebras",
}


def llm_provider(default: str = SERVER_DEFAULT_PROVIDER) -> str:
    """LLM_PROVIDER from the environment, lower-cased, or the given default."""
    return (os.getenv("LLM_PROVIDER", "").strip() or default).lower()


def llm_key_env_for_provider(provider: str) -> str:
    """Name of the env var holding the API key for a provider (anthropic for unknown names)."""
    return _PROVIDERS.get(provider, _PROVIDERS["anthropic"])[1]


def provider_of_client(client: BaseLLMClient | None) -> str | None:
    """Provider name for an existing client, or None when it cannot be inferred."""
    if client is None:
        return None
    named = getattr(client, "provider", None)
    if isinstance(named, str) and named.strip():
        return named.strip().lower()
    return _CLIENT_PROVIDER.get(client.__class__.__name__)


def create_llm_client(
    provider: str | None = None,
    default_provider: str = SERVER_DEFAULT_PROVIDER,
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
    max_completion_tokens: int | None = None,
) -> BaseLLMClient:
    """Build the client for a provider (or LLM_PROVIDER). Raises ValueError when it cannot.

    ``model`` and ``reasoning_effort`` override the provider's env defaults when set.
    ``max_completion_tokens`` is a Cerebras output cap; other providers ignore it.
    Omitting all overrides keeps the historical constructor call (env-only configuration).
    """
    name = (provider or llm_provider(default_provider)).strip().lower()
    entry = _PROVIDERS.get(name)
    if entry is None:
        raise ValueError(f"Unsupported LLM_PROVIDER: {name}")
    model_name = (model or "").strip() or None
    effort = (reasoning_effort or "").strip() or None
    cap = max_completion_tokens if name == "cerebras" else None
    if model_name is None and effort is None and cap is None:
        return entry[0]()
    kwargs: dict[str, Any] = {}
    if model_name is not None:
        kwargs["default_model"] = model_name
    if effort is not None:
        if name == "anthropic":
            kwargs["effort"] = effort
        else:
            kwargs["reasoning_effort"] = effort
    if cap is not None:
        kwargs["max_completion_tokens"] = cap
    return entry[0](**kwargs)
