"""Unit tests for cheat-mode behaviors structural validation."""

import pytest

from core.api.behaviors_validation import (
    BehaviorsValidationError,
    MAX_RULE_COUNT,
    validate_behaviors_dict,
)


def test_validate_happy_path():
    behaviors = {"Combat": "Attacks deal 1-3 damage.", "Goblins": "Act every turn."}
    result = validate_behaviors_dict(behaviors)
    assert result == behaviors


def test_validate_strips_whitespace():
    result = validate_behaviors_dict({"  Combat  ": "  Deal damage.  "})
    assert result == {"Combat": "Deal damage."}


def test_validate_rejects_empty_dict():
    with pytest.raises(BehaviorsValidationError, match="At least one"):
        validate_behaviors_dict({})


def test_validate_rejects_invalid_key():
    with pytest.raises(BehaviorsValidationError, match="invalid"):
        validate_behaviors_dict({"bad key": "Some rule text here."})


def test_validate_rejects_duplicate_keys_after_normalization():
    # Keys that differ only by surrounding whitespace collapse to the same key.
    with pytest.raises(BehaviorsValidationError, match="Duplicate"):
        validate_behaviors_dict({"Combat": "Rule A.", " Combat ": "Rule B."})


def test_validate_rejects_empty_value():
    with pytest.raises(BehaviorsValidationError, match="cannot be empty"):
        validate_behaviors_dict({"Combat": "   "})


def test_validate_rejects_too_many_rules():
    behaviors = {f"Rule{i}": f"Text {i}." for i in range(MAX_RULE_COUNT + 1)}
    with pytest.raises(BehaviorsValidationError, match="Too many"):
        validate_behaviors_dict(behaviors)