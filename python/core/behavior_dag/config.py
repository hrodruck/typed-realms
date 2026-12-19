"""Feature flag and engine-critical rule keys for the Behavior DAG."""

from __future__ import annotations

import os

# These rules stay in every turn prompt. The compiler cannot mark them conditional.
ENGINE_ALWAYS_ON = frozenset({
    "Routing",
    "TypingWindow",
    "OneAction",
    "TwoActions",
    "NoWaiting",
    "ActionValidity",
    "PlayerView",
    "General",
})


def enabled() -> bool:
    """True only when BEHAVIOR_DAG is on/true/1/yes. Unset means off."""
    return os.getenv("BEHAVIOR_DAG", "").strip().lower() in {"1", "on", "true", "yes"}


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        value = default
    return max(low, min(high, value))


def selector_timeout_ms() -> int:
    """BEHAVIOR_DAG_SELECTOR_TIMEOUT_MS. Default 8 seconds."""
    return _env_int("BEHAVIOR_DAG_SELECTOR_TIMEOUT_MS", 8000, 200, 60_000)


def compiler_timeout_ms() -> int:
    """BEHAVIOR_DAG_COMPILER_TIMEOUT_MS. Default 90 seconds."""
    return _env_int("BEHAVIOR_DAG_COMPILER_TIMEOUT_MS", 90_000, 1_000, 300_000)


def blast_radius_limit() -> int:
    """Warn when a rule's causal transitive closure reaches this many other rules."""
    return _env_int("BEHAVIOR_DAG_BLAST_RADIUS", 8, 2, 100)
