"""Object lookup helpers for lockstep mode.

Closing lines are owned by the realm (model narration / closing_status), not parsed from state text.
"""

from __future__ import annotations

from typing import Any, Optional

from .board import controlled_by_name


def find_inventory_key(objects: dict[str, Any], body_key: str) -> Optional[str]:
    """Find the inventory object key belonging to body_key via explicit InventoryKey or ControlledBy."""
    body = objects.get(body_key)
    if isinstance(body, dict):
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
    if "Inventory" in objects and isinstance(objects["Inventory"], dict):
        return "Inventory"
    return None
