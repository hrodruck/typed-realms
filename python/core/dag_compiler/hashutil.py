"""Stable hashes of free-text behavior programs."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping


def normalize_rule_text(text: Any) -> str:
    """Collapse whitespace so trivial edits do not bust the compile cache."""
    return " ".join(str(text or "").split())


def rule_sha256(text: Any) -> str:
    return hashlib.sha256(normalize_rule_text(text).encode("utf-8")).hexdigest()


def behaviors_sha256(behaviors: Mapping[str, Any] | None) -> str:
    """sha256 of normalized rule texts, keyed by rule name (order-independent)."""
    payload = {
        str(key): normalize_rule_text(value)
        for key, value in sorted((behaviors or {}).items(), key=lambda item: str(item[0]))
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def rule_hashes(behaviors: Mapping[str, Any] | None) -> dict[str, str]:
    return {str(key): rule_sha256(value) for key, value in (behaviors or {}).items()}
