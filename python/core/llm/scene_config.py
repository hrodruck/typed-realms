"""Per-scene LLM and TickArrival overrides from level JSON.

A scene file may set optional top-level blocks:

    "LLM": {"provider": "celeris", "model": "celeris-1-magnus", "reasoning_effort": "low"}
    "TickArrival": {"provider": "openrouter", "model": "meta/muse-ember",
                    "reasoning_effort": "low", "thinking": "on"}

Omitted fields (or omitted blocks) fall back to the server environment
(LLM_PROVIDER, TICK_ARRIVAL_*, and each provider's own model/effort vars).
Nested keys may be lowercase (as above) or PascalCase.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

from .factory import SUPPORTED_LLM_PROVIDERS

LLM_KEY = "LLM"
TICK_ARRIVAL_KEY = "TickArrival"

# Arrival calls use the tick-chain role builder (celeris | openrouter | cerebras).
TICK_ARRIVAL_PROVIDERS = frozenset({"celeris", "openrouter", "cerebras"})

_THINKING_ON = frozenset({"1", "on", "true", "yes"})
_THINKING_OFF = frozenset({"0", "off", "false", "no"})


class SceneLLMConfigError(ValueError):
    """Scene LLM or TickArrival block is malformed or names an unsupported provider."""


@dataclass(frozen=True)
class SceneLLMConfig:
    provider: Optional[str] = None
    model: Optional[str] = None
    reasoning_effort: Optional[str] = None

    def is_empty(self) -> bool:
        return not (self.provider or self.model or self.reasoning_effort)


@dataclass(frozen=True)
class SceneTickArrivalConfig:
    provider: Optional[str] = None
    model: Optional[str] = None
    reasoning_effort: Optional[str] = None
    thinking: Optional[bool] = None

    def is_empty(self) -> bool:
        return not (
            self.provider or self.model or self.reasoning_effort or self.thinking is not None
        )

    def as_overrides(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.provider:
            out["provider"] = self.provider
        if self.model:
            out["model"] = self.model
        if self.reasoning_effort:
            out["reasoning_effort"] = self.reasoning_effort
        if self.thinking is not None:
            out["thinking"] = self.thinking
        return out


def _field(block: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in block:
            return block[name]
    return None


def _optional_str(block: Mapping[str, Any], key_label: str, *names: str) -> Optional[str]:
    raw = _field(block, *names)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise SceneLLMConfigError(f"{key_label}.{names[0]} must be a string.")
    text = raw.strip()
    return text or None


def _optional_thinking(block: Mapping[str, Any], key_label: str) -> Optional[bool]:
    raw = _field(block, "thinking", "Thinking", "enabled", "Enabled")
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)) and raw in (0, 1) and not isinstance(raw, bool):
        return bool(raw)
    if isinstance(raw, str):
        value = raw.strip().lower()
        if not value:
            return None
        if value in _THINKING_ON:
            return True
        if value in _THINKING_OFF:
            return False
    raise SceneLLMConfigError(
        f"{key_label}.thinking must be on/off (or true/false)."
    )


def _block(level: Optional[Mapping[str, Any]], key: str) -> Optional[Mapping[str, Any]]:
    if not isinstance(level, Mapping) or key not in level:
        return None
    value = level.get(key)
    if value is None:
        return None
    if not isinstance(value, Mapping):
        raise SceneLLMConfigError(f"{key} must be an object.")
    return value


def parse_scene_llm(level: Optional[Mapping[str, Any]]) -> Optional[SceneLLMConfig]:
    """Parse the scene LLM block. None when the block is omitted or empty.

    Raises SceneLLMConfigError for a malformed block or an unsupported provider.
    """
    block = _block(level, LLM_KEY)
    if block is None:
        return None
    provider = _optional_str(block, LLM_KEY, "provider", "Provider")
    if provider is not None:
        provider = provider.lower()
        if provider not in SUPPORTED_LLM_PROVIDERS:
            allowed = ", ".join(sorted(SUPPORTED_LLM_PROVIDERS))
            raise SceneLLMConfigError(
                f"LLM.provider '{provider}' is not supported. Use one of: {allowed}."
            )
    cfg = SceneLLMConfig(
        provider=provider,
        model=_optional_str(block, LLM_KEY, "model", "Model"),
        reasoning_effort=_optional_str(block, LLM_KEY, "reasoning_effort", "ReasoningEffort"),
    )
    return None if cfg.is_empty() else cfg


def parse_scene_tick_arrival(
    level: Optional[Mapping[str, Any]],
) -> Optional[SceneTickArrivalConfig]:
    """Parse the scene TickArrival block. None when the block is omitted or empty.

    Raises SceneLLMConfigError for a malformed block or an unsupported provider.
    """
    block = _block(level, TICK_ARRIVAL_KEY)
    if block is None:
        return None
    provider = _optional_str(block, TICK_ARRIVAL_KEY, "provider", "Provider")
    if provider is not None:
        provider = provider.lower()
        if provider not in TICK_ARRIVAL_PROVIDERS:
            allowed = ", ".join(sorted(TICK_ARRIVAL_PROVIDERS))
            raise SceneLLMConfigError(
                f"TickArrival.provider '{provider}' is not supported. Use one of: {allowed}."
            )
    cfg = SceneTickArrivalConfig(
        provider=provider,
        model=_optional_str(block, TICK_ARRIVAL_KEY, "model", "Model"),
        reasoning_effort=_optional_str(
            block, TICK_ARRIVAL_KEY, "reasoning_effort", "ReasoningEffort"
        ),
        thinking=_optional_thinking(block, TICK_ARRIVAL_KEY),
    )
    return None if cfg.is_empty() else cfg


def runtime_scene_llm(level: Optional[Mapping[str, Any]]) -> Optional[SceneLLMConfig]:
    """Like parse_scene_llm, but a bad block is ignored so play falls back to env defaults."""
    try:
        return parse_scene_llm(level)
    except SceneLLMConfigError:
        return None


def runtime_scene_tick_arrival(
    level: Optional[Mapping[str, Any]],
) -> Optional[SceneTickArrivalConfig]:
    """Like parse_scene_tick_arrival, but a bad block is ignored so play falls back to env."""
    try:
        return parse_scene_tick_arrival(level)
    except SceneLLMConfigError:
        return None


def validate_scene_llm_blocks(level: Mapping[str, Any]) -> None:
    """Raise SceneLLMConfigError when a present LLM or TickArrival block is invalid."""
    parse_scene_llm(level)
    parse_scene_tick_arrival(level)
