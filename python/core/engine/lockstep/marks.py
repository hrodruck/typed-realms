"""Realm-defined overlay marks and generic geometry shapes (including actor-anchored marks).

No mark object name (such as DangerMark) is hard-coded in the engine.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from .board import Board, chebyshev


@dataclass(frozen=True)
class MarkSpec:
    name: str
    object_key: str
    default_shape: str = "tiles"
    default_params: dict[str, Any] = field(default_factory=dict)


@dataclass
class ActiveMark:
    mark_id: str
    mark_name: str
    object_key: str
    shape: str
    origin: Optional[tuple[int, int]] = None
    anchor: Optional[str] = None
    facing: Optional[tuple[int, int]] = None  # None when anchored => follow anchor's facing
    params: dict[str, Any] = field(default_factory=dict)
    tiles: set[tuple[int, int]] = field(default_factory=set)
    clear_at: Optional[float] = None


def load_mark_specs(level_data: dict[str, Any]) -> dict[str, MarkSpec]:
    """Load realm mark definitions from level_data['Marks']."""
    raw = level_data.get("Marks")
    if not isinstance(raw, dict):
        return {}
    specs: dict[str, MarkSpec] = {}
    for name, cfg in raw.items():
        if not isinstance(cfg, dict):
            continue
        obj_key = str(cfg.get("object") or cfg.get("object_key") or name).strip()
        if not obj_key:
            continue
        default_shape = str(cfg.get("shape", "tiles") or "tiles").strip().lower()
        default_params = dict(cfg.get("params") or {})
        for k in ("radius", "length", "range", "half_angle", "width"):
            if k in cfg and k not in default_params:
                default_params[k] = cfg[k]
        specs[str(name)] = MarkSpec(
            name=str(name),
            object_key=obj_key,
            default_shape=default_shape,
            default_params=default_params,
        )
    return specs


def compute_shape_tiles(
    shape: str,
    origin: Optional[tuple[int, int]],
    facing: Optional[tuple[int, int]],
    params: dict[str, Any],
    rows: int,
    cols: int,
) -> set[tuple[int, int]]:
    """Generic grid geometry: tiles, radius, line, cone."""
    out: set[tuple[int, int]] = set()
    shape_l = shape.strip().lower()

    if shape_l == "tiles":
        raw_tiles = params.get("tiles") or []
        for item in raw_tiles:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                try:
                    r, c = int(item[0]), int(item[1])
                except (TypeError, ValueError):
                    continue
                if 0 <= r < rows and 0 <= c < cols:
                    out.add((r, c))
        return out

    if origin is None:
        return out
    orow, ocol = origin

    if shape_l == "radius":
        radius = max(0, int(params.get("radius", 1) or 1))
        include_origin = bool(params.get("include_origin", False))
        for r in range(max(0, orow - radius), min(rows, orow + radius + 1)):
            for c in range(max(0, ocol - radius), min(cols, ocol + radius + 1)):
                if not include_origin and (r, c) == origin:
                    continue
                if chebyshev((r, c), origin) <= radius:
                    out.add((r, c))
        return out

    fdr, fdc = facing if facing and (facing[0] != 0 or facing[1] != 0) else (1, 0)

    if shape_l == "line":
        length = max(1, int(params.get("length", params.get("range", 3)) or 3))
        for step in range(1, length + 1):
            r = orow + fdr * step
            c = ocol + fdc * step
            if 0 <= r < rows and 0 <= c < cols:
                out.add((r, c))
            else:
                break
        return out

    if shape_l == "cone":
        length = max(1, int(params.get("length", params.get("range", 4)) or 4))
        for r in range(rows):
            for c in range(cols):
                if (r, c) == origin:
                    continue
                dr = r - orow
                dc = c - ocol
                dist = max(abs(dr), abs(dc))
                if dist > length:
                    continue
                # Project onto facing vector; within 45-degree half-angle cone.
                dot = dr * fdr + dc * fdc
                if dot <= 0:
                    continue
                # Perpendicular distance check: |cross| <= dot
                cross = abs(dr * fdc - dc * fdr)
                if cross <= dot:
                    out.add((r, c))
        return out

    return out


def sync_marks_to_board(
    board: Board,
    active_marks: dict[str, ActiveMark],
    mark_specs: dict[str, MarkSpec],
) -> None:
    """Recompute all active marks (updating anchored origins/facings) and write overlay tokens."""
    all_mark_obj_keys = {spec.object_key for spec in mark_specs.values()}
    for m in active_marks.values():
        all_mark_obj_keys.add(m.object_key)

    # Clear existing mark overlays from the grid.
    for obj_key in all_mark_obj_keys:
        board.remove(obj_key)

    # Recompute tiles and drop marks whose anchor is no longer in this room.
    to_drop: list[str] = []
    for mid, mark in active_marks.items():
        origin = mark.origin
        facing = mark.facing
        if mark.anchor:
            apos = board.find_actor(mark.anchor)
            if apos is None:
                to_drop.append(mid)
                continue
            origin = apos
            if facing is None:
                facing = board.facing.get(mark.anchor, (1, 0))
        mark.tiles = compute_shape_tiles(
            mark.shape, origin, facing, mark.params, board.rows, board.cols,
        )
        for r, c in mark.tiles:
            board.place(mark.object_key, r, c)

    for mid in to_drop:
        active_marks.pop(mid, None)
