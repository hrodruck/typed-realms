"""Which objects are player bodies: the ones whose state says "ControlledBy: <player>".

Older realms have no ControlledBy and keep their one body under the key "PlayerBody"; that name is only
the fallback. No dependencies, so the engine and the API can both use it.
"""
from __future__ import annotations

import re
from typing import Any, List

LEGACY_BODY_KEY = "PlayerBody"

CONTROLLED_RE = re.compile(r"ControlledBy\s*:\s*([^;,()\n]+)", re.IGNORECASE)


def controlled_by(state: Any) -> str:
    """The player named in a state's "ControlledBy: <name>" ("" when none)."""
    m = CONTROLLED_RE.search(str(state or ""))
    return m.group(1).strip().rstrip(".") if m else ""


def player_body_keys(objects: Any, on_grid_only: bool = True) -> List[str]:
    """Every player body: the objects with a ControlledBy state, else the legacy PlayerBody.

    With on_grid_only, a body declared with in_grid false is left out (it is not expected on the Grid).
    """
    if not isinstance(objects, dict):
        return []

    def wanted(obj: Any) -> bool:
        return not (on_grid_only and isinstance(obj, dict) and obj.get("in_grid") is False)

    controlled = [(k, o) for k, o in objects.items() if isinstance(o, dict) and controlled_by(o.get("state", ""))]
    if controlled:
        return [k for k, o in controlled if wanted(o)]
    return [LEGACY_BODY_KEY] if LEGACY_BODY_KEY in objects and wanted(objects[LEGACY_BODY_KEY]) else []


def level_body_key(objects: Any) -> str:
    """The level's own player body: the first object with a ControlledBy state, else PlayerBody (older levels), else ""."""
    if not isinstance(objects, dict):
        return ""
    for key, obj in objects.items():
        if isinstance(obj, dict) and controlled_by(obj.get("state", "")):
            return key
    return LEGACY_BODY_KEY if LEGACY_BODY_KEY in objects else ""
