"""Fast semantic selector over 1-line conditional rule headers."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Mapping, Sequence

from core.llm.json_extract import parse_json_object
from core.llm.usage import LLMUsage

from .clients import (
    client_configured,
    create_selector_client,
    model_of,
    selector_model,
    selector_provider,
    selector_setting,
)
from .config import selector_timeout_ms
from .log import client_fields, usage_fields

SELECTOR_PROMPT = """You select which conditional game rules might matter this turn.
Bias toward high recall: if a rule could possibly apply, include it. When unsure, include it.

Player command:
{command}

Terse state:
{state}

Conditional rule headers (key: When summary):
{headers}

Return ONLY JSON: {{"selected": ["RuleKey", ...]}}
Use only keys from the list above. You may return an empty list if none could apply.
"""


def terse_state(objects: Mapping[str, Any] | None, states: Mapping[str, Any] | None = None) -> str:
    rows: list[str] = []
    source = states if isinstance(states, Mapping) and states else None
    if source is None and isinstance(objects, Mapping):
        source = {
            name: (obj.get("state") if isinstance(obj, Mapping) else obj)
            for name, obj in objects.items()
        }
    if not isinstance(source, Mapping):
        return "(none)"
    for name, value in source.items():
        text = " ".join(str(value or "").split())
        if len(text) > 160:
            text = text[:157] + "..."
        rows.append(f"- {name}: {text}")
    return "\n".join(rows) if rows else "(none)"


def selector_prompt(command: str, state: str, headers: Mapping[str, str]) -> str:
    lines = [f"- {key}: {header}" for key, header in headers.items()]
    return SELECTOR_PROMPT.format(
        command=command or "(none)",
        state=state or "(none)",
        headers="\n".join(lines) if lines else "(none)",
    )


def parse_selected(reply: str, allowed: Sequence[str]) -> list[str]:
    allowed_set = set(allowed)
    parsed = parse_json_object(reply or "")
    raw: list[Any]
    if isinstance(parsed, dict):
        value = parsed.get("selected", parsed.get("rules", parsed.get("keys")))
        raw = value if isinstance(value, list) else []
    else:
        raw = []
        try:
            loaded = json.loads(reply)
            if isinstance(loaded, list):
                raw = loaded
        except Exception:
            raw = []
    selected: list[str] = []
    for item in raw:
        key = str(item or "").strip()
        if key in allowed_set and key not in selected:
            selected.append(key)
    return selected


async def _complete(client: Any, prompt: str, model: str, timeout_s: float) -> tuple[str, LLMUsage | None, str]:
    async def call() -> tuple[str, LLMUsage | None]:
        method = getattr(client, "generate_with_usage", None)
        if method is not None:
            try:
                result = await method(prompt, model=model)
            except TypeError:
                result = await method(prompt)
            usage = getattr(result, "usage", None)
            text = getattr(result, "text", None)
            body = str(text if text is not None else result or "")
            return body, usage if isinstance(usage, LLMUsage) else None
        body = str(await client.generate(prompt, model=model))
        return body, None

    try:
        text, usage = await asyncio.wait_for(call(), timeout=timeout_s)
        return text, usage, ""
    except Exception as exc:
        return "", None, f"{type(exc).__name__}: {exc}"


async def select_headers(
    headers: Mapping[str, str],
    command: str,
    state: str,
    *,
    client: Any = None,
) -> dict[str, Any]:
    """Ask the selector which conditional keys might apply. High-recall bias."""
    started = time.perf_counter()
    allowed = list(headers.keys())
    thinking_raw = selector_setting("THINKING")
    thinking_default = thinking_raw.lower() not in ("off", "false", "0", "no")
    effort_default = selector_setting("REASONING_EFFORT") or None
    if not allowed:
        role = client_fields(
            None,
            provider=selector_provider(),
            model=selector_model(),
            thinking=thinking_default,
            reasoning_effort=effort_default,
        )
        return {
            "selected": [],
            "selector_ms": 0.0,
            "fallback": "",
            **role,
            **usage_fields(None),
        }

    owns = client is None
    active = client
    fallback = ""
    selected: list[str] = []
    usage = None
    model = selector_model()
    provider = selector_provider()
    try:
        if active is None:
            if not client_configured(provider):
                fallback = "missing API key"
            else:
                active = create_selector_client()
        if active is not None and not fallback:
            model = model_of(active, model)
            provider = str(getattr(active, "provider", "") or provider)
            prompt = selector_prompt(command, state, headers)
            text, usage, error = await _complete(
                active, prompt, model, selector_timeout_ms() / 1000,
            )
            if error:
                fallback = error
            else:
                selected = parse_selected(text, allowed)
                if not selected and "selected" not in (text or "") and parse_json_object(text or "") is None:
                    fallback = "unparseable selector reply"
    except Exception as exc:
        fallback = f"{type(exc).__name__}: {exc}"
    finally:
        if owns and active is not None:
            close = getattr(active, "close", None)
            if close is not None:
                try:
                    await close()
                except Exception:
                    pass

    selector_ms = round((time.perf_counter() - started) * 1000, 2)
    role = client_fields(
        active,
        provider=provider,
        model=model,
        thinking=bool(getattr(active, "thinking")) if active is not None and hasattr(active, "thinking") else thinking_default,
        reasoning_effort=str(getattr(active, "reasoning_effort", None) or effort_default or "") or None,
    )
    return {
        "selected": selected,
        "selector_ms": selector_ms,
        "fallback": fallback,
        **role,
        **usage_fields(usage),
    }
