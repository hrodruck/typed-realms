"""Server-side hotkey slots: nine per seat (member), kept for the session only.

The client holds an in-memory copy so key presses stay instant; edits come back here. A realm may
override the default slots with a top-level "Hotkeys" list, and a realm with "StarterChants"
(class -> [{name, text}, ...]) puts that class's starter chant texts into the first empty slots
the first time a player's body state shows 'Class: <name>' for one of its classes (read like
ControlledBy; the model writes the class).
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
# Spellings the model may write for a class, mapped to the StarterChants key.
CLASS_ALIASES = {"daynight": "daynight mage", "day night mage": "daynight mage"}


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


def defaults_for(entry: Optional[Dict[str, Any]], level: Optional[Dict[str, Any]] = None) -> List[str]:
    """Session defaults if set, else the realm's Hotkeys, else the global defaults."""
    stored = (entry or {}).get("hotkey_defaults") if isinstance(entry, dict) else None
    if isinstance(stored, list) and stored:
        return normalize(stored)
    if isinstance(level, dict):
        return realm_slots(level)
    return list(DEFAULT_SLOTS)


def slots_for(member: Dict[str, Any], entry: Dict[str, Any]) -> List[str]:
    """This seat's slots, created from the session's defaults on first use."""
    slots = member.get("hotkeys")
    if not isinstance(slots, list) or len(slots) != SLOT_COUNT:
        slots = defaults_for(entry)
        member["hotkeys"] = slots
    return slots


def reset_session(entry: Dict[str, Any], members: List[Dict[str, Any]], level: Optional[Dict[str, Any]]) -> None:
    """A new run: every seat goes back to the realm's defaults and may get a starter chant again."""
    entry["hotkey_defaults"] = realm_slots(level)
    for m in members:
        m["hotkeys"] = list(entry["hotkey_defaults"])
        m.pop("hotkey_class", None)


def class_of(state: Any) -> str:
    """The class named in a state's "Class: <name>" ("" when none)."""
    m = CLASS_RE.search(str(state or ""))
    return m.group(1).strip().rstrip(".") if m else ""


def _class_key(name: str) -> str:
    key = " ".join(str(name or "").strip().lower().split())
    return CLASS_ALIASES.get(key, key)


def starter_chants(level: Optional[Dict[str, Any]], name: str) -> List[str]:
    """The realm's starter chant texts for this class (case-insensitive), or []."""
    table = (level or {}).get("StarterChants") if isinstance(level, dict) else None
    if not isinstance(table, dict) or not name:
        return []
    want = _class_key(name)
    if want in ("", "none"):
        return []
    for key, chants in table.items():
        if _class_key(key) == want and isinstance(chants, list):
            texts = [str(c.get("text", "")).strip()[:SLOT_MAX_LEN] for c in chants if isinstance(c, dict)]
            return [t for t in texts if t]
    return []


def apply_starter_chants(member: Dict[str, Any], entry: Dict[str, Any], body_state: Any,
                         level: Optional[Dict[str, Any]]) -> bool:
    """Once per seat and run: when the body first shows a class the realm has starter chants for,
    write their texts into the first empty slots (a chant already in a slot is not added twice).
    True when the slots changed."""
    if member.get("hotkey_class"):
        return False
    name = class_of(body_state)
    chants = starter_chants(level, name)
    if not chants:
        return False
    slots = slots_for(member, entry)
    changed = False
    for text in chants:
        if text in slots:
            continue
        for i, cur in enumerate(slots):
            if not cur.strip():
                slots[i] = text
                changed = True
                break
    member["hotkey_class"] = name
    return changed
