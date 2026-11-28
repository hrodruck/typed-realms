"""Structural validation for cheat-mode behavior dictionary updates."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Dict, Mapping

MAX_RULE_COUNT = 40
KEY_MAX_LEN = 64
VALUE_MAX_LEN = 2000
MAX_PAYLOAD_BYTES = 32 * 1024

_KEY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")

_PUBLISHED_LEVELS_DIR = Path(__file__).resolve().parents[2] / "levels"


@lru_cache(maxsize=1)
def published_long_rule_texts() -> frozenset[str]:
    """Rule texts over VALUE_MAX_LEN that ship in the repo's published levels.

    Those texts were reviewed with the code, so a level that carries one of them unchanged
    (a snapshot of a published level, a library copy) is not refused for its length.
    """
    texts: set[str] = set()
    for path in sorted(_PUBLISHED_LEVELS_DIR.glob("*.json")):
        try:
            rules = json.loads(path.read_text(encoding="utf-8")).get("Behaviors", {})
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(rules, dict):
            texts.update(
                v.strip() for v in rules.values() if isinstance(v, str) and len(v.strip()) > VALUE_MAX_LEN
            )
    return frozenset(texts)


class BehaviorsValidationError(ValueError):
    """Raised when a behaviors dict fails structural validation."""


def long_rule_keys(behaviors: Mapping[str, str]) -> list[str]:
    """Names of the rules whose text is over VALUE_MAX_LEN characters (after trimming)."""
    return [
        str(k).strip()
        for k, v in behaviors.items()
        if isinstance(v, str) and len(v.strip()) > VALUE_MAX_LEN
    ]


def validate_behaviors_dict(
    behaviors: Dict[str, str],
    *,
    allow_long_rules: bool = False,
    unchanged_from: Mapping[str, str] | None = None,
) -> Dict[str, str]:
    """Validate and return a normalized copy of the behaviors dict.

    The per-rule length limit (VALUE_MAX_LEN) is a cost guard and stays enforced by default.
    Long text that ships unchanged in a published level (published_long_rule_texts) is
    accepted, so published levels stay usable. Two opt-outs exist besides that:

    - ``allow_long_rules``: skip the limit (opening/viewing a level; the rule count and the
      total payload size caps still apply).
    - ``unchanged_from``: skip the limit only for a rule whose trimmed text is identical to
      the same rule in this baseline (a patch that leaves an existing long rule alone). New
      or edited rules are still held to the limit.

    Raises BehaviorsValidationError with a user-facing message on failure.
    """
    if not isinstance(behaviors, dict):
        raise BehaviorsValidationError("Behaviors must be a dictionary.")

    if len(behaviors) > MAX_RULE_COUNT:
        raise BehaviorsValidationError(
            f"Too many rules ({len(behaviors)}). Maximum is {MAX_RULE_COUNT}."
        )

    if len(behaviors) == 0:
        raise BehaviorsValidationError("At least one behavior rule is required.")

    serialized = json.dumps(behaviors, ensure_ascii=False)
    if len(serialized.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise BehaviorsValidationError(
            f"Behaviors payload too large ({len(serialized)} bytes). "
            f"Maximum is {MAX_PAYLOAD_BYTES} bytes."
        )

    normalized: Dict[str, str] = {}
    seen_keys: set[str] = set()

    for raw_key, raw_value in behaviors.items():
        if not isinstance(raw_key, str):
            raise BehaviorsValidationError("All behavior keys must be strings.")
        if not isinstance(raw_value, str):
            raise BehaviorsValidationError(f"Rule '{raw_key}' value must be a string.")

        key = raw_key.strip()
        value = raw_value.strip()

        if not key:
            raise BehaviorsValidationError("Behavior keys cannot be empty.")
        if not value:
            raise BehaviorsValidationError(f"Rule '{key}' value cannot be empty.")
        if len(key) > KEY_MAX_LEN:
            raise BehaviorsValidationError(
                f"Rule key '{key[:20]}…' exceeds maximum length of {KEY_MAX_LEN}."
            )
        if (
            len(value) > VALUE_MAX_LEN
            and not allow_long_rules
            and value not in published_long_rule_texts()
            and not _same_as_baseline(key, value, unchanged_from)
        ):
            raise BehaviorsValidationError(
                f"Rule '{key}' value exceeds maximum length of {VALUE_MAX_LEN} characters."
            )
        if not _KEY_PATTERN.match(key):
            raise BehaviorsValidationError(
                f"Rule key '{key}' is invalid. Use letters, digits, and underscores; "
                "must start with a letter."
            )
        if "\x00" in value:
            raise BehaviorsValidationError(f"Rule '{key}' contains invalid null characters.")
        if key in seen_keys:
            raise BehaviorsValidationError(f"Duplicate rule key '{key}'.")
        seen_keys.add(key)
        normalized[key] = value

    return normalized

def _same_as_baseline(key: str, value: str, baseline: Mapping[str, str] | None) -> bool:
    if not baseline:
        return False
    for base_key, base_value in baseline.items():
        if isinstance(base_key, str) and base_key.strip() == key and isinstance(base_value, str):
            return base_value.strip() == value
    return False
