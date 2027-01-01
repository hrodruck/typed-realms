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
    finish_reason: str | None = None
    reasoning: str = ""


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
    if cached_tokens is None:
        cached_tokens = _as_int(usage.get("cached_tokens")) or _as_int(usage.get("cache_read_input_tokens"))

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


# USD per 1 million tokens. Edit this table when a provider changes its rates.
# Unknown models get cost_usd=null in the logs (never a guessed price).
MODEL_PRICES_PER_MILLION: dict[str, dict[str, float]] = {
    # reasoning is already inside output tokens, so its rate matches output.
    "celeris-1-magnus": {"input": 0.20, "output": 0.70, "reasoning": 0.70, "cached": 0.02},
    "meta/muse-ember": {"input": 0.10, "output": 0.50, "reasoning": 0.50, "cached": 0.004},
}

# USD per generated image. A model with no row stays unpriced. Grok Imagine is
# not listed: it is not in use. Edit this table to change the FAL rate.
IMAGE_PRICES_PER_IMAGE: dict[str, float] = {
    "fal-ai/flux-2": 0.012,
}


def image_price_for_model(model: str | None) -> float | None:
    """USD for one image, or None when that model has no per-image price."""
    if not model:
        return None
    key = model.strip().lower()
    table = {name.lower(): rate for name, rate in IMAGE_PRICES_PER_IMAGE.items()}
    if key in table:
        return table[key]
    short = key.split("/")[-1]
    for name, rate in table.items():
        if name.split("/")[-1] == short:
            return rate
    return None


def fal_image_count(headers: Mapping[str, str] | None, body: Any) -> tuple[int, bool]:
    """How many images to bill, and whether FAL itself reported that count.

    A billable-unit header or body field is the provider's count, including a
    failed attempt it still charges. Without that, the count is the pictures
    in a successful body. Zero with reported False means this attempt was not
    reported as billed.
    """
    if headers:
        for name, value in headers.items():
            if str(name).lower() in ("x-fal-billable-units", "x-fal-billable-quantity"):
                try:
                    return max(0, int(float(value))), True
                except (TypeError, ValueError):
                    break
    if isinstance(body, Mapping):
        for name in ("billable_units", "billable_quantity"):
            if name in body:
                try:
                    return max(0, int(body[name])), True
                except (TypeError, ValueError):
                    break
        images = body.get("images")
        if isinstance(images, list):
            return len(images), False
    return 0, False


def image_charge(model: str | None, images: int, *, reported: bool) -> tuple[float | None, str, str]:
    """USD, status, and a note for one image call.

    Status is priced, not_billed, or unpriced. not_billed is a zero charge
    because the provider did not report the attempt as billed.
    """
    unit = image_price_for_model(model)
    if unit is None:
        return None, "unpriced", "no per-image price for this model"
    count = max(0, int(images))
    if reported:
        if count <= 0:
            return 0.0, "not_billed", "FAL reported zero billable images"
        return unit * count, "priced", "FAL reported billable units"
    if count <= 0:
        return 0.0, "not_billed", "no image returned; FAL did not report this attempt as billed"
    return unit * count, "priced", "per successful image; FAL did not report failed attempts as billed"


def price_for_model(model: str | None) -> dict[str, float] | None:
    """Look up per-1M rates for a model name; None if the model is not in the table."""
    if not model:
        return None
    key = model.strip().lower()
    table = {name.lower(): rates for name, rates in MODEL_PRICES_PER_MILLION.items()}
    if key in table:
        return table[key]
    short = key.split("/")[-1]
    for name, rates in table.items():
        if name.split("/")[-1] == short:
            return rates
    return None


def is_reported_usage(usage: Any) -> bool:
    """True when usage came from the provider, not a character-length estimate."""
    if usage is None:
        return False
    estimated = usage.get("estimated") if isinstance(usage, Mapping) else getattr(usage, "estimated", False)
    return not bool(estimated)


def _token_fields(usage: Any) -> tuple[Any, int, int, int, int]:
    if isinstance(usage, Mapping):
        model = usage.get("model")
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        reasoning_tokens = int(usage.get("reasoning_tokens") or 0)
        cached_tokens = int(usage.get("cached_tokens") or 0)
    else:
        model = getattr(usage, "model", None)
        input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
        reasoning_tokens = int(getattr(usage, "reasoning_tokens", 0) or 0)
        cached_tokens = int(getattr(usage, "cached_tokens", 0) or 0)
    return model, input_tokens, output_tokens, reasoning_tokens, cached_tokens


def priced_amount(usage: Any) -> float | None:
    """USD from the one price table, or None when the model has no row.

    Reasoning tokens are taken out of the output bucket and billed at the
    reasoning rate. When that rate equals the output rate, the total matches
    billing the whole output bucket once.
    """
    if usage is None:
        return None
    model, input_tokens, output_tokens, reasoning_tokens, cached_tokens = _token_fields(usage)
    prices = price_for_model(str(model) if model else None)
    if prices is None:
        return None
    reasoning_tokens = min(max(reasoning_tokens, 0), output_tokens)
    cached = min(max(cached_tokens, 0), input_tokens)
    fresh = input_tokens - cached
    visible_output = output_tokens - reasoning_tokens
    return (
        fresh * prices["input"]
        + cached * prices.get("cached", prices["input"])
        + visible_output * prices["output"]
        + reasoning_tokens * prices.get("reasoning", prices["output"])
    ) / 1_000_000


def cost_usd(usage: Any) -> float | None:
    """USD for one call, or None when the model is unknown or usage was estimated."""
    if not is_reported_usage(usage):
        return None
    return priced_amount(usage)


def format_cost_usd(value: float | None) -> str:
    return "null" if value is None else f"{value:.8f}"


def account_cost(usage: Any) -> tuple[float | None, str]:
    """USD and a status: priced, estimated, or unpriced."""
    if usage is None:
        return None, "unpriced"
    amount = priced_amount(usage)
    if amount is None:
        return None, "unpriced"
    return amount, "estimated" if not is_reported_usage(usage) else "priced"
