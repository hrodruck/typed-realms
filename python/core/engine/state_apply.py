"""Shared generic state-change applier used by Turn, Timeline, and Lockstep engines.

Pure mechanical state plumbing: field merge, null-delete (object record + grid tokens),
and ending-status flags. Zero game meaning or special-case fallbacks unless explicitly opted in.
"""

from __future__ import annotations

import copy
from typing import Any, Callable, Optional


def remove_token_from_grid(
    grid: list[list[str]],
    obj_key: str,
    tile: Optional[tuple[int, int]] = None,
    *,
    empty_fallback: Optional[str] = None,
) -> None:
    """Remove obj_key from one tile or from every tile in a 2D semicolon-delimited grid."""
    if not obj_key or not grid:
        return
    if tile is not None:
        r, c = tile
        if 0 <= r < len(grid) and 0 <= c < len(grid[r]):
            toks = [t for t in str(grid[r][c]).split(";") if t]
            new_toks = [t for t in toks if t != obj_key]
            if len(new_toks) != len(toks):
                grid[r][c] = ";".join(new_toks) if new_toks else (empty_fallback or "")
        return
    for r, row in enumerate(grid):
        if not isinstance(row, list):
            continue
        for c, cell in enumerate(row):
            if not isinstance(cell, str):
                continue
            toks = [t for t in cell.split(";") if t]
            if obj_key in toks:
                kept = [t for t in toks if t != obj_key]
                row[c] = ";".join(kept) if kept else (empty_fallback or "")


def delete_object(
    objects: dict[str, Any],
    grid: list[list[str]],
    obj_key: str,
    *,
    states: Optional[dict[str, Any]] = None,
) -> bool:
    """Delete an object record from objects (and optional states) and clear all its grid tokens."""
    if not obj_key:
        return False
    existed = obj_key in objects
    objects.pop(obj_key, None)
    if states is not None:
        states.pop(obj_key, None)
    remove_token_from_grid(grid, obj_key)
    return existed


def apply_object_patch(
    objects: dict[str, Any],
    obj_key: str,
    patch: dict[str, Any],
    *,
    states: Optional[dict[str, Any]] = None,
    strip_fn: Optional[Callable[[Any], Any]] = None,
    copy_split_fill_cell: bool = False,
) -> dict[str, Any]:
    """Merge every field in patch into objects[obj_key], or create a new object with those fields."""
    clean_patch = copy.deepcopy(patch)
    if strip_fn is not None:
        for field_name in ("state", "sprite_description"):
            if field_name in clean_patch:
                clean_patch[field_name] = strip_fn(clean_patch[field_name])

    existing = objects.get(obj_key)
    if isinstance(existing, dict):
        merged = {**existing, **clean_patch}
        objects[obj_key] = merged
    else:
        if copy_split_fill_cell and "fill_cell" not in clean_patch:
            base = objects.get(str(obj_key).split("_", 1)[0])
            if isinstance(base, dict) and "fill_cell" in base:
                clean_patch["fill_cell"] = base["fill_cell"]
        objects[obj_key] = clean_patch
        merged = clean_patch

    if states is not None and "state" in clean_patch:
        states[obj_key] = clean_patch["state"]
    return merged


def apply_object_updates(
    objects: dict[str, Any],
    grid: list[list[str]],
    updates: dict[str, Any],
    *,
    states: Optional[dict[str, Any]] = None,
    strip_fn: Optional[Callable[[Any], Any]] = None,
    copy_split_fill_cell: bool = False,
    clear_grid_on_delete: bool = True,
) -> list[str]:
    """Apply a mapping of {obj_key: None | dict} updates. Returns keys deleted via None."""
    removed: list[str] = []
    if not isinstance(updates, dict):
        return removed
    for obj_key, update in updates.items():
        key = str(obj_key).strip()
        if not key:
            continue
        if update is None:
            existed = key in objects
            objects.pop(key, None)
            if states is not None:
                states.pop(key, None)
            if clear_grid_on_delete:
                remove_token_from_grid(grid, key)
            if existed:
                removed.append(key)
        elif isinstance(update, dict):
            apply_object_patch(
                objects,
                key,
                update,
                states=states,
                strip_fn=strip_fn,
                copy_split_fill_cell=copy_split_fill_cell,
            )
    return removed


def apply_ending_status(
    ending_status: Any,
    *,
    current: tuple[bool, bool, bool] = (False, False, False),
) -> tuple[bool, bool, bool]:
    """Parse HasEnded/HasWon/HasLost (or snake_case equivalents) into (has_ended, has_won, has_lost)."""
    has_ended, has_won, has_lost = current
    if not isinstance(ending_status, dict):
        return (has_ended, has_won, has_lost)

    def _pick(pascal: str, snake: str) -> Optional[bool]:
        if pascal in ending_status and ending_status[pascal] is not None:
            return bool(ending_status[pascal])
        if snake in ending_status and ending_status[snake] is not None:
            return bool(ending_status[snake])
        return None

    won_v = _pick("HasWon", "has_won")
    lost_v = _pick("HasLost", "has_lost")
    ended_v = _pick("HasEnded", "has_ended")

    if won_v is not None:
        has_won = won_v
    if lost_v is not None:
        has_lost = lost_v
    if ended_v is not None:
        has_ended = ended_v
    if has_won or has_lost:
        has_ended = True
    return (has_ended, has_won, has_lost)

def add_token_to_cell(grid: list[list[str]], obj_key: str, row: int, col: int) -> bool:
    """Add obj_key to one cell, keeping the other layers already written there."""
    if not obj_key or not isinstance(grid, list):
        return False
    if not (0 <= row < len(grid) and isinstance(grid[row], list) and 0 <= col < len(grid[row])):
        return False
    toks = [t for t in str(grid[row][col]).split(";") if t]
    if obj_key not in toks:
        toks.append(obj_key)
    grid[row][col] = ";".join(toks)
    return True


def teleport_token(grid: list[list[str]], obj_key: str, row: int, col: int) -> bool:
    """Move obj_key straight to (row, col): clear it from every cell, then add it to the target.

    No path or walkability check: the caller already chose the destination.
    """
    if not obj_key or not isinstance(grid, list):
        return False
    if not (0 <= row < len(grid) and isinstance(grid[row], list) and 0 <= col < len(grid[row])):
        return False
    remove_token_from_grid(grid, obj_key)
    return add_token_to_cell(grid, obj_key, row, col)
