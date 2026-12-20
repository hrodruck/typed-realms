"""JSON extraction, Behaviors validation, and exact rule diffs."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

from core.llm.json_extract import parse_json_object

_KEY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
KEY_MAX_LEN = 64


class DagCompilerError(ValueError):
    """Raised when a level, compile artifact, or fix payload is invalid."""


def extract_json_object(text: str) -> dict[str, Any]:
    parsed = parse_json_object(text)
    if not isinstance(parsed, dict):
        snippet = (text or "").strip().replace("\n", " ")[:240]
        raise DagCompilerError(f"LLM reply was not a JSON object: {snippet}")
    return parsed


def validate_behaviors(raw: Any, *, source: str = "Behaviors") -> dict[str, str]:
    """Return a normalized dict[str, str] of free-text rules, or raise."""
    if not isinstance(raw, Mapping):
        raise DagCompilerError(f"{source} must be a JSON object of rule key to free-text string.")
    if not raw:
        raise DagCompilerError(f"{source} must contain at least one rule.")
    normalized: dict[str, str] = {}
    seen: set[str] = set()
    for raw_key, raw_value in raw.items():
        if not isinstance(raw_key, str):
            raise DagCompilerError(f"{source} keys must be strings.")
        if not isinstance(raw_value, str):
            raise DagCompilerError(f"Rule '{raw_key}' must be a free-text string.")
        key = raw_key.strip()
        value = raw_value.strip()
        if not key:
            raise DagCompilerError(f"{source} keys cannot be empty.")
        if not value:
            raise DagCompilerError(f"Rule '{key}' cannot be empty.")
        if len(key) > KEY_MAX_LEN:
            raise DagCompilerError(f"Rule key '{key[:20]}…' exceeds {KEY_MAX_LEN} characters.")
        if not _KEY_PATTERN.match(key):
            raise DagCompilerError(
                f"Rule key '{key}' is invalid. Use letters, digits, and underscores; "
                "must start with a letter."
            )
        if "\x00" in value:
            raise DagCompilerError(f"Rule '{key}' contains invalid null characters.")
        if key in seen:
            raise DagCompilerError(f"Duplicate rule key '{key}'.")
        seen.add(key)
        normalized[key] = value
    return normalized


def behaviors_from_fix_payload(payload: Mapping[str, Any]) -> dict[str, str]:
    """Accept {Behaviors: {...}} or a bare rule dict."""
    if "Behaviors" in payload:
        return validate_behaviors(payload.get("Behaviors"), source="Fix Behaviors")
    if payload and all(isinstance(k, str) and isinstance(v, str) for k, v in payload.items()):
        return validate_behaviors(payload, source="Fix Behaviors")
    raise DagCompilerError("Fix reply must contain a Behaviors object of free-text rules.")


def behaviors_diff(before: Mapping[str, str], after: Mapping[str, str]) -> dict[str, Any]:
    """Exact added / edited / removed rule keys, plus per-rule text pairs."""
    added = [k for k in after if k not in before]
    removed = [k for k in before if k not in after]
    edited = [k for k in after if k in before and before[k] != after[k]]
    unchanged = [k for k in after if k in before and before[k] == after[k]]
    return {
        "added": added,
        "edited": edited,
        "removed": removed,
        "unchanged": unchanged,
        "added_count": len(added),
        "edited_count": len(edited),
        "removed_count": len(removed),
        "changes": {
            "added": {k: after[k] for k in added},
            "edited": {k: {"before": before[k], "after": after[k]} for k in edited},
            "removed": {k: before[k] for k in removed},
        },
    }


def load_level(path_text: str) -> dict[str, Any]:
    try:
        data = json.loads(path_text)
    except json.JSONDecodeError as exc:
        raise DagCompilerError(f"Level file is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise DagCompilerError("Level JSON must be an object.")
    if "Behaviors" not in data:
        raise DagCompilerError("Level JSON is missing Behaviors.")
    data = dict(data)
    data["Behaviors"] = validate_behaviors(data.get("Behaviors"), source="Level Behaviors")
    return data
