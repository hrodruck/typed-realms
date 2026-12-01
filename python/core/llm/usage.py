"""Token usage reported by an LLM call, used for cost accounting.

Output tokens are the billable output and already include reasoning tokens.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

# Rough size of a token in characters, used only when the API omits usage.
_CHARS_PER_TOKEN = 4


@dataclass(frozen=True)
class LLMUsage:
    model: str
    input_tokens: int
    output_tokens: int
    reasoning_tokens: int = 0
    estimated: bool = False
    cached_tokens: int = 0  # prompt tokens served from the provider's prefix cache


@dataclass(frozen=True)
class LLMResult:
    text: str
    usage: LLMUsage
    stopped: bool = False  # a streamed call cut short by its caller (should_stop)


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text or "") / _CHARS_PER_TOKEN)


def estimate_usage(model: str, prompt: str, reply: str, reasoning: str = "") -> LLMUsage:
    """Length-based estimate for when the API does not report usage."""
    reasoning_tokens = estimate_tokens(reasoning)
    return LLMUsage(
        model=model,
        input_tokens=estimate_tokens(prompt),
        output_tokens=estimate_tokens(reply) + reasoning_tokens,
        reasoning_tokens=reasoning_tokens,
        estimated=True,
    )


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def usage_from_openai_response(
    data: Mapping[str, Any],
    model: str,
    prompt: str,
    reply: str,
    reasoning: str = "",
) -> LLMUsage:
    """Read an OpenAI-style `usage` block; fall back to an estimate when it is missing.

    Celeris reports reasoning tokens inside completion_tokens
    (total = prompt + completion), so completion_tokens is the billable output.
    If the numbers disagree, the larger reading is kept so cost is never undercounted.
    """
    usage = data.get("usage") if isinstance(data, Mapping) else None
    if not isinstance(usage, Mapping):
        return estimate_usage(model, prompt, reply, reasoning)

    prompt_tokens = _as_int(usage.get("prompt_tokens"))
    completion_tokens = _as_int(usage.get("completion_tokens"))
    total_tokens = _as_int(usage.get("total_tokens"))
    details = usage.get("completion_tokens_details")
    reasoning_tokens = _as_int(details.get("reasoning_tokens")) if isinstance(details, Mapping) else None
    reasoning_tokens = reasoning_tokens or 0
    prompt_details = usage.get("prompt_tokens_details")
    cached_tokens = _as_int(prompt_details.get("cached_tokens")) if isinstance(prompt_details, Mapping) else None

    if prompt_tokens is None and completion_tokens is None:
        return estimate_usage(model, prompt, reply, reasoning)

    estimated = False
    if prompt_tokens is None:
        prompt_tokens = estimate_tokens(prompt)
        estimated = True
    if completion_tokens is None:
        completion_tokens = estimate_tokens(reply) + reasoning_tokens
        estimated = True

    output_tokens = max(completion_tokens, reasoning_tokens)
    if total_tokens is not None and total_tokens > prompt_tokens + output_tokens:
        output_tokens = total_tokens - prompt_tokens

    return LLMUsage(
        model=str(data.get("model") or model),
        input_tokens=prompt_tokens,
        output_tokens=output_tokens,
        reasoning_tokens=reasoning_tokens,
        estimated=estimated,
        cached_tokens=cached_tokens or 0,
    )