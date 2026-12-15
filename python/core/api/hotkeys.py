"""Server-side hotkey slots: nine per seat (member), kept for the session only.

The client holds an in-memory copy so key presses stay instant; edits come back here. A realm may
override the default slots with a top-level "Hotkeys" list.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

SLOT_COUNT = 9
SLOT_MAX_LEN = 2000
DEFAULT_SLOTS: List[str] = [
    "",
    "",
    "Attack the nearest creature",
    "Dodge away from the nearest threat",
    "Hide in the nearest cover",
    "Look around",
    "",
    "",
    "",
]


def normalize(values: Any) -> List[str]:
    """Exactly nine strings (missing slots empty, extras dropped, each capped)."""
    out = [""] * SLOT_COUNT
    if isinstance(values, list):
        for i, v in enumerate(values[:SLOT_COUNT]):
            out[i] = str(v if v is not None else "").strip()[:SLOT_MAX_LEN]
    return out


def realm_slots(level: Optional[Dict[str, Any]]) -> List[str]:
    """The realm's "Hotkeys" override, else the defaults."""
    value = (level or {}).get("Hotkeys") if isinstance(level, dict) else None
    return normalize(value) if isinstance(value, list) and value else list(DEFAULT_SLOTS)


def slots_for(member: Dict[str, Any], entry: Dict[str, Any]) -> List[str]:
    """This seat's slots, created from the session's defaults on first use."""
    slots = member.get("hotkeys")
    if not isinstance(slots, list) or len(slots) != SLOT_COUNT:
        defaults = entry.get("hotkey_defaults")
        slots = normalize(defaults) if isinstance(defaults, list) else list(DEFAULT_SLOTS)
        member["hotkeys"] = slots
    return slots


def reset_session(entry: Dict[str, Any], members: List[Dict[str, Any]], level: Optional[Dict[str, Any]]) -> None:
    """A new run: every seat goes back to the realm's defaults."""
    entry["hotkey_defaults"] = realm_slots(level)
    for m in members:
        m["hotkeys"] = list(entry["hotkey_defaults"])
