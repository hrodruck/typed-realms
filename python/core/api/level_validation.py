"""Structural validation for full level payloads (Level Editor apply/register/sync, level patches).

Raises a domain error instead of HTTPException so non-HTTP callers (the level patch step,
MCP tools, headless tests) can share the exact checks the API endpoints use.
"""

from __future__ import annotations

from typing import Mapping

from core.llm.scene_config import SceneLLMConfigError, validate_scene_llm_blocks

from .behaviors_validation import BehaviorsValidationError, validate_behaviors_dict
from .models import LevelApplyRequest

MAX_GRID_SIZE = 30
MAX_OBJECTS = 200
MAX_CELL_CHARS = 256
MAX_OBJECT_NAME_LEN = 64
MAX_OBJECT_TEXT_CHARS = 1024
MAX_MESSAGE_CHARS = 2048

_LEVEL_NAME_MESSAGE = "Level name must be alphanumeric + underscore and ≤64 chars."


class LevelStructureError(ValueError):
    """Raised when a level payload fails structural validation (user-facing message)."""


def _is_identifier(text: str) -> bool:
    return all((c.isalnum() and c.isascii()) or c == "_" for c in text)


def validate_level_structure(
    body: LevelApplyRequest,
    *,
    require_name: bool = False,
    unchanged_rules_from: Mapping[str, str] | None = None,
) -> None:
    """Shared structural checks for apply/register/sync and level patches (no moderation).

    ``unchanged_rules_from``: only for level patches. Rules identical to this baseline keep
    passing even when over the length limit; every new or edited rule is still capped.
    """
    level_name = (body.level_name or "").strip()
    if require_name and not level_name:
        raise LevelStructureError("level_name is required.")
    if level_name:
        if len(level_name) > 64:
            raise LevelStructureError(_LEVEL_NAME_MESSAGE)
        if not _is_identifier(level_name):
            raise LevelStructureError(_LEVEL_NAME_MESSAGE)

    grid = body.Grid or []
    objects = body.Objects or {}
    if not grid or not isinstance(grid, list):
        raise LevelStructureError("Grid must be a non-empty 2D array.")
    if len(grid) > MAX_GRID_SIZE or any(
        len(row) > MAX_GRID_SIZE for row in grid if isinstance(row, list)
    ):
        raise LevelStructureError("Grid too large (max 30x30).")
    for row in grid:
        if isinstance(row, list):
            for cell in row:
                if isinstance(cell, str) and len(cell) > MAX_CELL_CHARS:
                    raise LevelStructureError("Grid cell text too long (max 256 chars).")

    if not isinstance(objects, dict) or len(objects) > MAX_OBJECTS:
        raise LevelStructureError("Too many objects (max 200).")

    for obj_key in list(objects.keys()):
        if not isinstance(obj_key, str):
            raise LevelStructureError("Object names must be strings.")
        key = obj_key.strip()
        if not key:
            raise LevelStructureError("Object names cannot be empty.")
        if len(key) > MAX_OBJECT_NAME_LEN:
            raise LevelStructureError("Object name too long (max 64).")
        if not _is_identifier(key):
            raise LevelStructureError("Object names must be alphanumeric + underscore only.")
        obj = objects[obj_key]
        if not isinstance(obj, dict):
            raise LevelStructureError(f"Object '{key}' must be a dictionary.")
        for field in ("state", "sprite_description"):
            val = obj.get(field)
            if isinstance(val, str) and len(val) > MAX_OBJECT_TEXT_CHARS:
                raise LevelStructureError(
                    f"Field '{field}' in object '{key}' is too long (max 1024 chars)."
                )

    if isinstance(body.InitialMessage, str) and len(body.InitialMessage) > MAX_MESSAGE_CHARS:
        raise LevelStructureError("InitialMessage is too long (max 2048 characters).")
    if (
        isinstance(body.PlayerInstructions, str)
        and len(body.PlayerInstructions) > MAX_MESSAGE_CHARS
    ):
        raise LevelStructureError("PlayerInstructions is too long (max 2048 characters).")

    try:
        validate_behaviors_dict(body.Behaviors or {}, unchanged_from=unchanged_rules_from)
    except BehaviorsValidationError as e:
        raise LevelStructureError(str(e)) from e

    try:
        validate_scene_llm_blocks(
            {
                "LLM": body.LLM,
                "TickArrival": body.TickArrival,
                "TickSpeculate": body.TickSpeculate,
            }
        )
    except SceneLLMConfigError as e:
        raise LevelStructureError(str(e)) from e

    raw_world = getattr(body, "PersistentWorld", None)
    if raw_world is not None:
        if not isinstance(raw_world, dict):
            raise LevelStructureError("PersistentWorld must be an object.")
        world = str(raw_world.get("world") or "").strip()
        if not world:
            raise LevelStructureError("PersistentWorld.world is required.")
        if "reset_after_empty_seconds" in raw_world and raw_world.get("reset_after_empty_seconds") is not None:
            try:
                seconds = int(raw_world["reset_after_empty_seconds"])
            except (TypeError, ValueError) as e:
                raise LevelStructureError("PersistentWorld.reset_after_empty_seconds must be an integer.") from e
            if seconds < 0:
                raise LevelStructureError("PersistentWorld.reset_after_empty_seconds must be >= 0.")
