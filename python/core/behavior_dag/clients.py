"""Role clients for the Behavior DAG compiler and the runtime header selector.

Selector settings follow the tick-chain role pattern:
  TICK_SELECTOR_PROVIDER / MODEL / THINKING / REASONING_EFFORT / PROVIDERS
Compiler settings:
  BEHAVIOR_DAG_COMPILER_PROVIDER / MODEL / THINKING / REASONING_EFFORT / PROVIDERS
"""

from __future__ import annotations

import os
from typing import Any

from core.llm.base import BaseLLMClient
from core.llm.factory import llm_key_env_for_provider

SELECTOR_DEFAULTS = {
    "PROVIDER": "celeris",
    "MODEL": "celeris-1-magnus",
    "THINKING": "off",
    "REASONING_EFFORT": "low",
    "PROVIDERS": "",
}
COMPILER_DEFAULTS = {
    "PROVIDER": "celeris",
    "MODEL": "celeris-1-magnus",
    "THINKING": "on",
    "REASONING_EFFORT": "low",
    "PROVIDERS": "",
}


def _providers(raw: str) -> list[str]:
    return [p.strip() for p in raw.split(",") if p.strip()]


def selector_setting(key: str) -> str:
    return os.getenv(f"TICK_SELECTOR_{key}", "").strip() or SELECTOR_DEFAULTS[key]


def compiler_setting(key: str) -> str:
    return os.getenv(f"BEHAVIOR_DAG_COMPILER_{key}", "").strip() or COMPILER_DEFAULTS[key]


def selector_model() -> str:
    return selector_setting("MODEL")


def compiler_model() -> str:
    return compiler_setting("MODEL")


def selector_provider() -> str:
    return selector_setting("PROVIDER").lower()


def compiler_provider() -> str:
    return compiler_setting("PROVIDER").lower()


def client_configured(provider: str) -> bool:
    env_name = llm_key_env_for_provider(provider)
    return bool(os.getenv(env_name, "").strip())


def _build_client(provider: str, model: str, thinking: str, effort: str, pinned_raw: str) -> BaseLLMClient:
    if provider == "celeris":
        from core.llm.celeris_client import CelerisClient, api_url_for_model

        client = CelerisClient(api_url=api_url_for_model(model), default_model=model)
        client.thinking = thinking.lower() not in ("off", "false", "0", "no")
        client.reasoning_effort = effort.lower() if effort.lower() in ("low", "medium", "xhigh") else "low"
        return client
    if provider == "openrouter":
        from core.llm.openrouter_client import OpenRouterClient

        pinned = _providers(pinned_raw)
        return OpenRouterClient(
            default_model=model,
            reasoning_effort=effort,
            provider_order=pinned,
            allow_fallbacks=False if pinned else None,
        )
    from core.llm.factory import create_llm_client

    return create_llm_client(provider, default_provider=provider)


def create_selector_client() -> BaseLLMClient:
    return _build_client(
        selector_provider(),
        selector_model(),
        selector_setting("THINKING"),
        selector_setting("REASONING_EFFORT"),
        selector_setting("PROVIDERS"),
    )


def create_compiler_client() -> BaseLLMClient:
    return _build_client(
        compiler_provider(),
        compiler_model(),
        compiler_setting("THINKING"),
        compiler_setting("REASONING_EFFORT"),
        compiler_setting("PROVIDERS"),
    )


def model_of(client: Any, fallback: str) -> str:
    return str(getattr(client, "default_model", None) or getattr(client, "model", None) or fallback)
