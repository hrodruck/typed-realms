"""Level patches: small, reviewable edits to a level JSON.

One shared step used by the in-editor level assistant, the MCP tools, and headless tests:

- ``apply_level_patch`` applies a list of ops to a deep copy of a level (pure, no I/O).
- ``apply_and_check_patch`` applies a patch, then runs the same structural validation as the
  Level Editor endpoints, the Behaviors validation, and the content-safety moderation.
- ``summarize_patch`` returns a one-line description for the library version history.

Patch shape::

    {"ops": [
        {"op": "set_behavior", "key": "Poltergeist", "value": "..."},
        {"op": "remove_behavior", "key": "OldRule"},
        {"op": "set_object", "name": "Lantern", "value": {"z_index": 80, ...}},
        {"op": "remove_object", "name": "Stool"},
        {"op": "set_cell", "x": 3, "y": 4, "value": "Floor;Lantern"},
        {"op": "resize_grid", "rows": 12, "cols": 12, "fill": "Floor"},
        {"op": "set_field", "field": "InitialMessage", "value": "..."}
    ]}

Grid coordinates are zero-based: ``x`` is the column, ``y`` is the row (``Grid[y][x]``).
"""

from __future__ import annotations

import copy
from typing import Any, Callable, Dict, List

from pydantic import ValidationError

from core.api.behaviors_moderation import ModerationResult, moderate_behaviors
from core.api.behaviors_validation import BehaviorsValidationError, validate_behaviors_dict
from core.domain.players import level_body_key
from core.llm.usage import LLMUsage
from core.api.level_validation import (
    MAX_GRID_SIZE,
    LevelStructureError,
    validate_level_structure,
)
from core.api.models import LevelApplyRequest

MAX_PATCH_OPS = 200
SUMMARY_MAX_CHARS = 160

PATCHABLE_FIELDS = (
    "InitialMessage",
    "PlayerInstructions",
    "Entrypoint",
    "LLM",
    "TickArrival",
    "TickSpeculate",
)

DEFAULT_REJECTION_REASON = "Proposed behaviors were rejected by content safety review."


class LevelPatchError(ValueError):
    """Raised when a patch is malformed or cannot be applied to the level."""


class LevelPatchRejectedError(Exception):
    """Raised when the patched level's Behaviors are rejected by content-safety review."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def split_cell(cell: str) -> List[str]:
    """Object names in a Grid cell (``;``-separated), stripped, empty parts dropped."""
    return [part.strip() for part in cell.split(";") if part.strip()]


def _fail(index: int, op_name: str, message: str) -> LevelPatchError:
    return LevelPatchError(f"Patch op {index} ({op_name}): {message}")


def _require_str(op: Dict[str, Any], field: str, index: int, op_name: str, *,
                 allow_empty: bool = False) -> str:
    value = op.get(field)
    if not isinstance(value, str):
        raise _fail(index, op_name, f"'{field}' must be a string.")
    if not allow_empty and not value.strip():
        raise _fail(index, op_name, f"'{field}' cannot be empty.")
    return value


def _require_int(op: Dict[str, Any], field: str, index: int, op_name: str) -> int:
    value = op.get(field)
    if not isinstance(value, int) or isinstance(value, bool):
        raise _fail(index, op_name, f"'{field}' must be an integer.")
    return value


def _grid_rows(level: Dict[str, Any], index: int, op_name: str) -> List[List[Any]]:
    grid = level.get("Grid")
    if not isinstance(grid, list) or not all(isinstance(row, list) for row in grid):
        raise _fail(index, op_name, "the level has no valid Grid (expected a 2D array).")
    return grid


def _dict_field(level: Dict[str, Any], field: str, index: int, op_name: str) -> Dict[str, Any]:
    value = level.setdefault(field, {})
    if not isinstance(value, dict):
        raise _fail(index, op_name, f"the level's {field} is not a dictionary.")
    return value


# ------------------------------------------------------------------
# Ops
# ------------------------------------------------------------------


def _op_set_behavior(level: Dict[str, Any], op: Dict[str, Any], index: int) -> None:
    key = _require_str(op, "key", index, "set_behavior").strip()
    value = _require_str(op, "value", index, "set_behavior")
    _dict_field(level, "Behaviors", index, "set_behavior")[key] = value


def _op_remove_behavior(level: Dict[str, Any], op: Dict[str, Any], index: int) -> None:
    key = _require_str(op, "key", index, "remove_behavior").strip()
    behaviors = _dict_field(level, "Behaviors", index, "remove_behavior")
    if key not in behaviors:
        raise _fail(index, "remove_behavior", f"no behavior named '{key}'.")
    del behaviors[key]


def _op_set_object(level: Dict[str, Any], op: Dict[str, Any], index: int) -> None:
    name = _require_str(op, "name", index, "set_object").strip()
    value = op.get("value")
    if not isinstance(value, dict):
        raise _fail(index, "set_object", "'value' must be an object dictionary.")
    _dict_field(level, "Objects", index, "set_object")[name] = copy.deepcopy(value)


def _op_remove_object(level: Dict[str, Any], op: Dict[str, Any], index: int) -> None:
    name = _require_str(op, "name", index, "remove_object").strip()
    objects = _dict_field(level, "Objects", index, "remove_object")
    if name not in objects:
        raise _fail(index, "remove_object", f"no object named '{name}'.")
    del objects[name]

    grid = level.get("Grid")
    if not isinstance(grid, list):
        return
    for row in grid:
        if not isinstance(row, list):
            continue
        for col, cell in enumerate(row):
            if isinstance(cell, str) and name in split_cell(cell):
                kept = [part for part in cell.split(";") if part.strip() and part.strip() != name]
                row[col] = ";".join(kept)


def _op_set_cell(level: Dict[str, Any], op: Dict[str, Any], index: int) -> None:
    x = _require_int(op, "x", index, "set_cell")
    y = _require_int(op, "y", index, "set_cell")
    value = _require_str(op, "value", index, "set_cell", allow_empty=True)
    grid = _grid_rows(level, index, "set_cell")
    if not 0 <= y < len(grid):
        raise _fail(index, "set_cell", f"y={y} is out of range (grid has {len(grid)} rows).")
    row = grid[y]
    if not 0 <= x < len(row):
        raise _fail(index, "set_cell", f"x={x} is out of range (row {y} has {len(row)} columns).")
    row[x] = value


def _op_resize_grid(level: Dict[str, Any], op: Dict[str, Any], index: int) -> None:
    rows = _require_int(op, "rows", index, "resize_grid")
    cols = _require_int(op, "cols", index, "resize_grid")
    fill = _require_str(op, "fill", index, "resize_grid", allow_empty=True)
    for label, size in (("rows", rows), ("cols", cols)):
        if not 1 <= size <= MAX_GRID_SIZE:
            raise _fail(
                index, "resize_grid", f"'{label}' must be between 1 and {MAX_GRID_SIZE}."
            )
    grid = _grid_rows(level, index, "resize_grid")
    resized: List[List[Any]] = []
    for y in range(rows):
        old_row = grid[y] if y < len(grid) else []
        resized.append([old_row[x] if x < len(old_row) else fill for x in range(cols)])
    level["Grid"] = resized


def _op_set_field(level: Dict[str, Any], op: Dict[str, Any], index: int) -> None:
    field = op.get("field")
    if field not in PATCHABLE_FIELDS:
        allowed = ", ".join(PATCHABLE_FIELDS)
        raise _fail(index, "set_field", f"'field' must be one of: {allowed}.")
    value = op.get("value")
    if field == "Entrypoint":
        if not isinstance(value, bool):
            raise _fail(index, "set_field", "Entrypoint 'value' must be true or false.")
        level[field] = value
        return
    if field in ("LLM", "TickArrival"):
        from core.llm.scene_config import SceneLLMConfigError, canonical_scene_block

        try:
            block = canonical_scene_block(field, value)
        except SceneLLMConfigError as e:
            raise _fail(index, "set_field", str(e)) from e
        if block is None:
            level.pop(field, None)
        else:
            level[field] = block
        return
    if field == "TickSpeculate":
        from core.llm.scene_config import SceneLLMConfigError, canonical_tick_speculate

        try:
            flag = canonical_tick_speculate(value)
        except SceneLLMConfigError as e:
            raise _fail(index, "set_field", str(e)) from e
        if flag is None:
            level.pop(field, None)
        else:
            level[field] = flag
        return
    if not isinstance(value, str):
        raise _fail(index, "set_field", f"{field} 'value' must be a string.")
    level[field] = value


_OPS: Dict[str, Callable[[Dict[str, Any], Dict[str, Any], int], None]] = {
    "set_behavior": _op_set_behavior,
    "remove_behavior": _op_remove_behavior,
    "set_object": _op_set_object,
    "remove_object": _op_remove_object,
    "set_cell": _op_set_cell,
    "resize_grid": _op_resize_grid,
    "set_field": _op_set_field,
}

SUPPORTED_OPS = tuple(_OPS.keys())


def _patch_ops(patch: Any) -> List[Any]:
    if not isinstance(patch, dict):
        raise LevelPatchError("Patch must be a dictionary with an 'ops' list.")
    ops = patch.get("ops", [])
    if not isinstance(ops, list):
        raise LevelPatchError("Patch 'ops' must be a list.")
    if len(ops) > MAX_PATCH_OPS:
        raise LevelPatchError(f"Too many patch ops ({len(ops)}). Maximum is {MAX_PATCH_OPS}.")
    return ops


# ------------------------------------------------------------------
# Public API
# ------------------------------------------------------------------


def apply_level_patch(level: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    """Apply ``patch`` to a deep copy of ``level`` and return the copy.

    Ops are applied in order. The input level is never mutated. Raises ``LevelPatchError``
    naming the op index for unknown ops, wrong types, missing targets, or out-of-range cells.
    """
    if not isinstance(level, dict):
        raise LevelPatchError("Level must be a dictionary.")
    ops = _patch_ops(patch)
    patched = copy.deepcopy(level)
    for index, op in enumerate(ops):
        if not isinstance(op, dict):
            raise LevelPatchError(f"Patch op {index}: each op must be a dictionary.")
        op_name = op.get("op")
        handler = _OPS.get(op_name) if isinstance(op_name, str) else None
        if handler is None:
            supported = ", ".join(SUPPORTED_OPS)
            raise LevelPatchError(
                f"Patch op {index}: unknown op {op_name!r}. Supported ops: {supported}."
            )
        handler(patched, op, index)
    return patched


def check_grid_references(level: Dict[str, Any]) -> None:
    """Every object named in a Grid cell must exist in Objects.

    Parts are stripped and empty parts are ignored, matching how existing levels write cells.
    Raises ``LevelStructureError``.
    """
    objects = level.get("Objects") or {}
    for y, row in enumerate(level.get("Grid") or []):
        if not isinstance(row, list):
            continue
        for x, cell in enumerate(row):
            if not isinstance(cell, str):
                continue
            for name in split_cell(cell):
                # A later room may leave out the player body: it arrives through PersistencyKeys,
                # and a direct start there gets the entrypoint's body.
                if name not in objects and name != "PlayerBody":
                    raise LevelStructureError(
                        f"Grid cell (x={x}, y={y}) references unknown object '{name}'."
                    )


def _player_is_on_grid_object(level: Dict[str, Any]) -> bool:
    """False when the player's body is declared with ``in_grid: false`` (e.g. 03_chess keeps it off the grid)."""
    objects = level.get("Objects")
    player = objects.get(level_body_key(objects)) if isinstance(objects, dict) else None
    return not (isinstance(player, dict) and player.get("in_grid") is False)


def _player_cell_count(level: Dict[str, Any]) -> int:
    body = level_body_key(level.get("Objects")) or "PlayerBody"
    return sum(
        1
        for row in (level.get("Grid") or [])
        if isinstance(row, list)
        for cell in row
        if isinstance(cell, str) and body in split_cell(cell)
    )


def player_left_grid(before: Dict[str, Any], after: Dict[str, Any]) -> bool:
    """True when a patch took a level's one on-grid PlayerBody off the grid (or duplicated it).

    Only applies to levels that keep PlayerBody on the grid: a PlayerBody declared with
    ``in_grid: false`` (before or after the patch) is not expected on the grid, so it never
    trips this check.
    """
    if not (_player_is_on_grid_object(before) and _player_is_on_grid_object(after)):
        return False
    return _player_cell_count(before) == 1 and _player_cell_count(after) != 1


def validate_level_dict(
    level: Dict[str, Any],
    *,
    require_name: bool = False,
    unchanged_rules_from: Dict[str, Any] | None = None,
) -> Dict[str, str]:
    """Run the Level Editor structural checks on a level dict (no moderation).

    ``unchanged_rules_from`` is the level's Behaviors before a patch: rules the patch left
    alone may stay over the length limit (so a level with long rules can still be edited);
    new or edited rules are held to it.

    Returns the normalized Behaviors. Raises ``LevelStructureError``.
    """
    try:
        body = LevelApplyRequest.model_validate(level)
    except ValidationError as e:
        first = e.errors()[0] if e.errors() else {}
        where = ".".join(str(part) for part in first.get("loc", ())) or "level"
        raise LevelStructureError(f"{where}: {first.get('msg', 'invalid value')}.") from e
    validate_level_structure(
        body, require_name=require_name, unchanged_rules_from=unchanged_rules_from
    )
    try:
        from core.llm.scene_config import SceneLLMConfigError, validate_scene_llm_blocks

        validate_scene_llm_blocks(level)
    except SceneLLMConfigError as e:
        raise LevelStructureError(str(e)) from e
    check_grid_references(level)
    try:
        return validate_behaviors_dict(
            body.Behaviors or {}, unchanged_from=unchanged_rules_from
        )
    except BehaviorsValidationError as e:  # pragma: no cover - covered by the structural check
        raise LevelStructureError(str(e)) from e


async def apply_and_check_patch(
    level: Dict[str, Any],
    patch: Dict[str, Any],
    *,
    on_usage: Callable[[LLMUsage], None] | None = None,
    moderate: bool = True,
) -> Dict[str, Any]:
    """Apply a patch, then run structural validation and content-safety moderation.

    Returns the patched level with normalized Behaviors. ``on_usage`` receives the
    moderation call's token usage. ``moderate=False`` skips the content-safety call; the
    level assistant uses it for patches its own model wrote (the MCP tools, whose patches
    come from outside, keep the check).

    Raises:
        LevelPatchError: the patch is malformed or cannot be applied.
        LevelStructureError: the patched level fails the Level Editor structural checks.
        LevelPatchRejectedError: moderation rejected the patched Behaviors.
        ModerationUnavailableError: the safety check could not run (fail closed).
    """
    patched = apply_level_patch(level, patch)
    before_rules = level.get("Behaviors") if isinstance(level.get("Behaviors"), dict) else None
    normalized = validate_level_dict(patched, unchanged_rules_from=before_rules)
    if not moderate:
        patched["Behaviors"] = normalized
        return patched
    if on_usage is None:
        result: ModerationResult = await moderate_behaviors(normalized)
    else:
        result = await moderate_behaviors(normalized, on_usage=on_usage)
    if not result.approved:
        raise LevelPatchRejectedError(result.reason or DEFAULT_REJECTION_REASON)
    patched["Behaviors"] = normalized
    return patched


def _describe_op(op: Any) -> str:
    if not isinstance(op, dict):
        return "invalid op"
    name = op.get("op")
    if name == "set_behavior":
        return f"set behavior {op.get('key')}"
    if name == "remove_behavior":
        return f"removed behavior {op.get('key')}"
    if name == "set_object":
        return f"set object {op.get('name')}"
    if name == "remove_object":
        return f"removed object {op.get('name')}"
    if name == "resize_grid":
        return f"resized grid to {op.get('cols')}x{op.get('rows')}"
    if name == "set_field":
        return f"changed {op.get('field')}"
    return f"{name}"


def summarize_patch(patch: Dict[str, Any]) -> str:
    """One-line human description of a patch, for the library version history.

    Never raises: malformed patches still get a best-effort summary.
    """
    ops = patch.get("ops") if isinstance(patch, dict) else None
    if not isinstance(ops, list) or not ops:
        return "No changes"

    parts: List[str] = []
    cell_count = 0
    for op in ops:
        if isinstance(op, dict) and op.get("op") == "set_cell":
            cell_count += 1
            continue
        text = _describe_op(op)
        if text not in parts:
            parts.append(text)
    if cell_count:
        parts.append(f"edited {cell_count} grid cell{'s' if cell_count != 1 else ''}")

    summary = "; ".join(parts)
    summary = summary[:1].upper() + summary[1:]
    if len(summary) > SUMMARY_MAX_CHARS:
        summary = summary[: SUMMARY_MAX_CHARS - 1].rstrip("; ,") + "…"
    return summary
