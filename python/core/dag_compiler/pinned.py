"""Core engine rule keys that stay always_on when present in a scene."""

from __future__ import annotations

PINNED_ENGINE_ALWAYS_ON = frozenset({
    "ActionValidity",
    "TwoActions",
    "OneAction",
    "Movement",
    "RigidBody",
    "OtherCharacters",
    "General",
    "PlayerView",
    "Routing",
    "RandomSystem",
    "Sprites",
    "Narration",
    "TypingWindow",
    "NoWaiting",
})


def pinned_keys_present(behaviors: dict[str, str] | None) -> list[str]:
    keys = behaviors or {}
    return sorted(k for k in keys if k in PINNED_ENGINE_ALWAYS_ON)


def merge_always_on(rule_key: str, model_always_on: bool) -> bool:
    """Pinned engine keys are always_on even if the compile pass marked them otherwise."""
    return bool(model_always_on) or rule_key in PINNED_ENGINE_ALWAYS_ON
