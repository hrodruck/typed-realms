"""Structural validation for cheat-mode behavior dictionary updates."""

from __future__ import annotations

import json
import re
from typing import Dict

MAX_RULE_COUNT = 40
KEY_MAX_LEN = 64
VALUE_MAX_LEN = 2000
MAX_PAYLOAD_BYTES = 32 * 1024

_KEY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


class BehaviorsValidationError(ValueError):
    """Raised when a behaviors dict fails structural validation."""


def validate_behaviors_dict(behaviors: Dict[str, str]) -> Dict[str, str]:
    """Validate and return a normalized copy of the behaviors dict.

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
        if len(value) > VALUE_MAX_LEN:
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