"""Shared helpers to read one JSON object out of an LLM reply.

Models wrap JSON in ```json fences, put a "json" tag or prose around it, or add a sentence after
it. `extract_json_object` returns the text of the first complete JSON object it can find (or the
stripped text when there is none, so callers' json.loads errors stay meaningful), and
`parse_json_object` returns that object as a dict or None. Used by content moderation and the
level assistant.
"""

from __future__ import annotations

import json
import re
from typing import Any

_FENCE = re.compile(r"```(?:\s*json)?\s*([\s\S]*?)```", re.IGNORECASE)
_DECODER = json.JSONDecoder(strict=False)


def _candidates(text: str) -> list[str]:
    stripped = (text or "").strip()
    out: list[str] = []
    for match in _FENCE.finditer(stripped):
        out.append(match.group(1).strip())
    if stripped.startswith("```"):
        # An opening fence without a closing one (cut off).
        out.append(re.sub(r"^```(?:\s*json)?\s*", "", stripped, count=1, flags=re.IGNORECASE))
    out.append(stripped)
    return out


def _first_object(text: str) -> tuple[str, Any] | None:
    """The first position where a complete JSON object decodes, scanning every '{'."""
    start = text.find("{")
    while start >= 0:
        try:
            value, end = _DECODER.raw_decode(text, start)
        except json.JSONDecodeError:
            start = text.find("{", start + 1)
            continue
        if isinstance(value, dict):
            return text[start:end], value
        start = text.find("{", end)
    return None


def extract_json_object(text: str) -> str:
    """Best-effort text of the first JSON object in `text` (fences, tags and prose tolerated).

    When no complete object decodes, falls back to the span from the first '{' to the last '}'
    (or the stripped text), so json.loads on the result raises a useful error.
    """
    for candidate in _candidates(text):
        found = _first_object(candidate)
        if found:
            return found[0]
    stripped = _candidates(text)[0] if _FENCE.search(text or "") else (text or "").strip()
    start, end = stripped.find("{"), stripped.rfind("}")
    if start >= 0 and end > start:
        return stripped[start : end + 1]
    return stripped


def parse_json_object(text: str) -> dict[str, Any] | None:
    """The first JSON object in `text` as a dict, or None."""
    for candidate in _candidates(text):
        found = _first_object(candidate)
        if found:
            return found[1]
    return None
