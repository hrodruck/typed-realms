"""Server-side hotkey slots: nine per seat (member), kept for the session only.

The client holds an in-memory copy so key presses stay instant; edits come back here. A realm may
override the default slots with a top-level "Hotkeys" list, and a realm with "StarterChants"
(class -> [{name, text}, ...]) fills slots 1 and 2 the first time a player's body state shows
'Class: <name>' for one of its classes (read like ControlledBy; the model writes the class).
"""

from __future__ import annotations

import re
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
CLASS_RE = re.compile(r"\bClass\s*:\s*([^;,()\n]+)", re.IGNORECASE)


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
    """A new run: every seat goes back to the realm's defaults and may get starter chants again."""
    entry["hotkey_defaults"] = realm_slots(level)
    for m in members:
        m["hotkeys"] = list(entry["hotkey_defaults"])
        m.pop("hotkey_class", None)


def class_of(state: Any) -> str:
    """The class named in a state's "Class: <name>" ("" when none)."""
    m = CLASS_RE.search(str(state or ""))
    return m.group(1).strip().rstrip(".") if m else ""


def starter_chants(level: Optional[Dict[str, Any]], name: str) -> List[Dict[str, Any]]:
    """The realm's starter chants for this class (case-insensitive), or []."""
    table = (level or {}).get("StarterChants") if isinstance(level, dict) else None
    if not isinstance(table, dict) or not name:
        return []
    want = name.strip().lower()
    for key, chants in table.items():
        if str(key).strip().lower() == want and isinstance(chants, list):
            return [c for c in chants if isinstance(c, dict)]
    return []


def apply_starter_chants(member: Dict[str, Any], entry: Dict[str, Any], body_state: Any,
                         level: Optional[Dict[str, Any]]) -> bool:
    """Once per seat and run: when the body first shows a class the realm has starter chants for,
    write their texts into slots 1 and 2. True when the slots changed."""
    if member.get("hotkey_class"):
        return False
    name = class_of(body_state)
    chants = starter_chants(level, name)
    if not chants:
        return False
    slots = slots_for(member, entry)
    for i, chant in enumerate(chants[:2]):
        slots[i] = str(chant.get("text", "")).strip()[:SLOT_MAX_LEN]
    member["hotkey_class"] = name
    return True
