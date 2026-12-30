"""Per-scene LLM, TickArrival, and TickSpeculate overrides from level JSON.

A scene file may set optional top-level blocks:

    "LLM": {"provider": "celeris", "model": "celeris-1-magnus", "reasoning_effort": "low",
            "max_completion_tokens": 32768}
    "TickArrival": {"provider": "openrouter", "model": "meta/muse-ember",
                    "reasoning_effort": "low", "thinking": "on"}
    "TickSpeculate": false

Omitted fields (or omitted blocks) fall back to the server environment
(LLM_PROVIDER, TICK_ARRIVAL_*, TICK_SPECULATE, and each provider's own model/effort vars).
``max_completion_tokens`` is a Cerebras output cap; other providers ignore it.
Nested keys may be lowercase (as above) or PascalCase.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Optional

from .factory import SUPPORTED_LLM_PROVIDERS

LLM_KEY = "LLM"
TICK_ARRIVAL_KEY = "TickArrival"
TICK_SPECULATE_KEY = "TickSpeculate"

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
    max_completion_tokens: Optional[int] = None

    def is_empty(self) -> bool:
        return not (
            self.provider
            or self.model
            or self.reasoning_effort
            or self.max_completion_tokens is not None
        )


@dataclass(frozen=True)
class SceneTickArrivalConfig:
    provider: Optional[str] = None
    model: Optional[str] = None
    reasoning_effort: Optional[str] = None
    thinking: Optional[bool] = None
    max_completion_tokens: Optional[int] = None

    def is_empty(self) -> bool:
        return not (
            self.provider
            or self.model
            or self.reasoning_effort
            or self.thinking is not None
            or self.max_completion_tokens is not None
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
        if self.max_completion_tokens is not None:
            out["max_completion_tokens"] = self.max_completion_tokens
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


def _optional_positive_int(block: Mapping[str, Any], key_label: str, *names: str) -> Optional[int]:
    raw = _field(block, *names)
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        raise SceneLLMConfigError(f"{key_label}.{names[0]} must be a positive integer.")
    return raw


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
        max_completion_tokens=_optional_positive_int(
            block, LLM_KEY, "max_completion_tokens", "MaxCompletionTokens"
        ),
    )
    return None if cfg.is_empty() else cfg


def parse_scene_tick_speculate(level: Optional[Mapping[str, Any]]) -> Optional[bool]:
    """Parse the scene TickSpeculate flag. None when omitted or null.

    Raises SceneLLMConfigError when the value is present but not a boolean
    (or an on/off equivalent).
    """
    if not isinstance(level, Mapping) or TICK_SPECULATE_KEY not in level:
        return None
    raw = level.get(TICK_SPECULATE_KEY)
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
    raise SceneLLMConfigError("TickSpeculate must be true or false.")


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
        max_completion_tokens=_optional_positive_int(
            block, TICK_ARRIVAL_KEY, "max_completion_tokens", "MaxCompletionTokens"
        ),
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


def runtime_scene_tick_speculate(level: Optional[Mapping[str, Any]]) -> Optional[bool]:
    """Like parse_scene_tick_speculate, but a bad value is ignored so play falls back to env."""
    try:
        return parse_scene_tick_speculate(level)
    except SceneLLMConfigError:
        return None


def validate_scene_llm_blocks(level: Mapping[str, Any]) -> None:
    """Raise SceneLLMConfigError when a present LLM, TickArrival, or TickSpeculate value is invalid."""
    parse_scene_llm(level)
    parse_scene_tick_arrival(level)
    parse_scene_tick_speculate(level)


def serialize_scene_llm(cfg: Optional[SceneLLMConfig]) -> Optional[dict[str, Any]]:
    """Canonical LLM block with only the fields that are set, or None when empty."""
    if cfg is None or cfg.is_empty():
        return None
    out: dict[str, Any] = {}
    if cfg.provider:
        out["provider"] = cfg.provider
    if cfg.model:
        out["model"] = cfg.model
    if cfg.reasoning_effort:
        out["reasoning_effort"] = cfg.reasoning_effort
    if cfg.max_completion_tokens is not None:
        out["max_completion_tokens"] = cfg.max_completion_tokens
    return out or None


def serialize_scene_tick_arrival(
    cfg: Optional[SceneTickArrivalConfig],
) -> Optional[dict[str, Any]]:
    """Canonical TickArrival block with only the fields that are set, or None when empty."""
    if cfg is None or cfg.is_empty():
        return None
    out: dict[str, Any] = {}
    if cfg.provider:
        out["provider"] = cfg.provider
    if cfg.model:
        out["model"] = cfg.model
    if cfg.reasoning_effort:
        out["reasoning_effort"] = cfg.reasoning_effort
    if cfg.thinking is not None:
        out["thinking"] = "on" if cfg.thinking else "off"
    if cfg.max_completion_tokens is not None:
        out["max_completion_tokens"] = cfg.max_completion_tokens
    return out or None


def canonical_scene_block(key: str, value: Any) -> Optional[dict[str, Any]]:
    """Validate a patch or editor value and return the stored block.

    ``None``, an empty string, or an empty object clears the override so the
    scene falls back to the server default. Raises SceneLLMConfigError when the
    value is malformed or names an unsupported provider.
    """
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    if not isinstance(value, Mapping):
        raise SceneLLMConfigError(
            f"{key} must be an object, or null to use the server default."
        )
    if key == LLM_KEY:
        return serialize_scene_llm(parse_scene_llm({LLM_KEY: value}))
    if key == TICK_ARRIVAL_KEY:
        return serialize_scene_tick_arrival(parse_scene_tick_arrival({TICK_ARRIVAL_KEY: value}))
    raise SceneLLMConfigError(f"{key} is not a scene model block.")


def canonical_tick_speculate(value: Any) -> Optional[bool]:
    """Validate a patch or editor TickSpeculate value.

    ``None`` or an empty string clears the override so the scene falls back to
    the server default. Raises SceneLLMConfigError when the value is malformed.
    """
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    parsed = parse_scene_tick_speculate({TICK_SPECULATE_KEY: value})
    if parsed is None:
        raise SceneLLMConfigError("TickSpeculate must be true or false.")
    return parsed
