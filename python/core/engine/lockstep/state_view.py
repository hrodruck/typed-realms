"""Derived closing lines (Health & Inventory) and clean player narration formatting.

Closing lines are always derived by code from current object state — never written by the model,
and never stale or contradictory. Only narration events are ever displayed as narration.
"""

from __future__ import annotations

import re
from typing import Any, Optional

from .board import controlled_by_name

_HEALTH_RE = re.compile(r"health\s*:\s*([^;,\n]+)", re.IGNORECASE)
_CLOSING_STRIP_RE = re.compile(r"(?:\n|\r\n)+(?:Health|Inventory)\s*:.*$", re.IGNORECASE | re.DOTALL)


def find_inventory_key(objects: dict[str, Any], body_key: str) -> Optional[str]:
    """Locate a player body's inventory object via InventoryKey or matching ControlledBy."""
    body = objects.get(body_key)
    if not isinstance(body, dict):
        return None
    explicit = body.get("InventoryKey")
    if isinstance(explicit, str) and explicit in objects:
        return explicit
    owner = controlled_by_name(body)
    if owner:
        for key, obj in objects.items():
            if key == body_key or not isinstance(obj, dict):
                continue
            if obj.get("in_grid") is False and controlled_by_name(obj).lower() == owner.lower():
                return key
    return None


def derive_health_line(objects: dict[str, Any], body_key: str) -> str:
    body = objects.get(body_key)
    if not isinstance(body, dict):
        return ""
    state = str(body.get("state", "") or "")
    m = _HEALTH_RE.search(state)
    if m:
        return f"Health: {m.group(1).strip().rstrip('.')}"
    return ""


def derive_inventory_line(objects: dict[str, Any], body_key: str) -> str:
    inv_key = find_inventory_key(objects, body_key)
    if not inv_key:
        return ""
    inv_obj = objects.get(inv_key)
    if not isinstance(inv_obj, dict):
        return ""
    raw = str(inv_obj.get("state", "") or "").strip()
    # Strip any ControlledBy metadata tag from the display line.
    cleaned = re.sub(r"ControlledBy\s*:\s*[^;,()\n]+[;,]?\s*", "", raw, flags=re.IGNORECASE).strip()
    cleaned = cleaned.rstrip(";, ").strip()
    return f"Inventory: {cleaned or 'empty'}"


def format_player_narration(text: str, objects: dict[str, Any], body_key: str) -> str:
    """Attach fresh state-derived Health and Inventory closing lines to a narration event."""
    clean = _CLOSING_STRIP_RE.sub("", str(text or "").strip()).strip()
    if not clean:
        return ""
    lines = [clean]
    h_line = derive_health_line(objects, body_key)
    i_line = derive_inventory_line(objects, body_key)
    closing = [ln for ln in (h_line, i_line) if ln]
    if closing:
        lines.append("\n".join(closing))
    return "\n\n".join(lines)
