"""Declarative movement library resolved strictly from the realm specification.

Engine bases: toward, away, random, jump, attach, hold.
No default movement entries or game-flavored outcome names live in engine code.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from .board import Board, DIRS_8, chebyshev

VALID_BASES = frozenset({"toward", "away", "random", "jump", "attach", "hold"})
_DIST_RE = re.compile(r"^distance\s+(\d+)$", re.IGNORECASE)


@dataclass(frozen=True)
class StopCondition:
    kind: str  # "arrived" | "adjacent" | "distance" | "never"
    distance: int = 0

    @classmethod
    def parse(cls, raw: Any) -> "StopCondition":
        text = str(raw or "arrived").strip().lower()
        if text in ("arrived", "at", "same"):
            return cls(kind="arrived", distance=0)
        if text in ("adjacent", "next_to"):
            return cls(kind="adjacent", distance=1)
        if text in ("never", "none", "forever"):
            return cls(kind="never", distance=0)
        m = _DIST_RE.match(text)
        if m:
            return cls(kind="distance", distance=max(1, int(m.group(1))))
        return cls(kind="arrived", distance=0)


@dataclass(frozen=True)
class LibraryEntry:
    name: str
    base: str
    speed: float = 1.0
    stop: StopCondition = field(default_factory=lambda: StopCondition("arrived", 0))
    offsets: tuple[tuple[int, int], ...] = ()
    area: Optional[tuple[int, int, int, int]] = None  # (r_min, c_min, r_max, c_max)
    animation: str = "walk"
    description: str = ""
    outcomes: dict[str, str] = field(default_factory=dict)
    detach: bool = False

    def outcome_name(self, generic_key: str) -> str:
        """Return the realm-configured outcome name, or a plain geometric fallback."""
        custom = self.outcomes.get(generic_key)
        if isinstance(custom, str) and custom.strip():
            return custom.strip()
        fallbacks = {
            "reached": "arrived",
            "blocked": "blocked",
            "no_progress": "can't gain distance",
            "missing_target": "target unavailable",
            "attached": "attached",
            "detached": "detached",
        }
        return fallbacks.get(generic_key, generic_key)


def load_movement_library(level_data: dict[str, Any]) -> dict[str, LibraryEntry]:
    """Load declarative movement entries from realm -> region -> room blocks."""
    raw_lib = level_data.get("MovementLibrary")
    if not isinstance(raw_lib, dict):
        return {}
    merged: dict[str, dict[str, Any]] = {}
    # Support layered {realm, region, room} or flat {entry_name: spec}
    has_layers = any(k in raw_lib for k in ("realm", "region", "room"))
    if has_layers:
        for layer in ("realm", "region", "room"):
            block = raw_lib.get(layer)
            if isinstance(block, dict):
                for name, spec in block.items():
                    if isinstance(spec, dict):
                        merged[str(name)] = spec
    else:
        for name, spec in raw_lib.items():
            if isinstance(spec, dict):
                merged[str(name)] = spec

    entries: dict[str, LibraryEntry] = {}
    for name, spec in merged.items():
        base = str(spec.get("base", "")).strip().lower()
        if base not in VALID_BASES:
            continue
        offsets_list: list[tuple[int, int]] = []
        raw_offsets = spec.get("offsets")
        if isinstance(raw_offsets, list):
            for item in raw_offsets:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    try:
                        offsets_list.append((int(item[0]), int(item[1])))
                    except (TypeError, ValueError):
                        pass
        area_tuple: Optional[tuple[int, int, int, int]] = None
        raw_area = spec.get("area")
        if isinstance(raw_area, (list, tuple)) and len(raw_area) == 4:
            try:
                area_tuple = tuple(int(x) for x in raw_area)  # type: ignore[assignment]
            except (TypeError, ValueError):
                area_tuple = None
        outcomes_map: dict[str, str] = {}
        raw_outcomes = spec.get("outcomes")
        if isinstance(raw_outcomes, dict):
            for k, v in raw_outcomes.items():
                if isinstance(v, str) and v.strip():
                    outcomes_map[str(k)] = v.strip()
        entries[name] = LibraryEntry(
            name=name,
            base=base,
            speed=float(spec.get("speed", 1.0) or 1.0),
            stop=StopCondition.parse(spec.get("stop")),
            offsets=tuple(offsets_list),
            area=area_tuple,
            animation=str(spec.get("animation", "walk") or "walk"),
            description=str(spec.get("description", "") or ""),
            outcomes=outcomes_map,
            detach=bool(spec.get("detach", False)),
        )
    return entries


@dataclass
class ActiveMovement:
    actor: str
    entry_name: str
    target: Optional[str] = None
    started_at: float = 0.0
    next_step_at: float = 0.0
    step_count: int = 0
    command_id: Optional[str] = None
    args: dict[str, Any] = field(default_factory=dict)


@dataclass
class MovementStepResult:
    moved: bool = False
    src: Optional[tuple[int, int]] = None
    dst: Optional[tuple[int, int]] = None
    animation: str = "walk"
    duration_s: float = 0.0
    finished: bool = False
    outcome: Optional[str] = None
    next_step_at: Optional[float] = None


def _target_positions(board: Board, target: Optional[str], anchors: dict[str, tuple[int, int]]) -> list[tuple[int, int]]:
    if not target:
        return []
    if target in anchors:
        return [anchors[target]]
    return board.find_positions(target)


def _deterministic_pick(actor: str, step_count: int, now: float, options: list[tuple[int, int]]) -> tuple[int, int]:
    """Deterministic seeded choice so projection and live execution always match."""
    digest = hashlib.sha256(f"{actor}:{step_count}:{round(now, 2)}".encode("utf-8")).digest()
    idx = int.from_bytes(digest[:4], "big") % len(options)
    return options[idx]


def step_movement(
    board: Board,
    active: ActiveMovement,
    now: float,
    library: dict[str, LibraryEntry],
    mark_object_keys: set[str],
    attachments: dict[str, set[str]],
    anchors: Optional[dict[str, tuple[int, int]]] = None,
) -> MovementStepResult:
    """Execute one step of an actor's active movement entry."""
    entry = library.get(active.entry_name)
    if entry is None:
        return MovementStepResult(finished=True, outcome="unknown movement")

    pos = board.find_actor(active.actor)
    if pos is None:
        return MovementStepResult(finished=True, outcome="actor unavailable")

    args = active.args or {}
    # Optional per-call duration limit
    raw_dur = args.get("duration")
    if isinstance(raw_dur, (int, float)) and raw_dur > 0:
        if now >= active.started_at + float(raw_dur) - 1e-6:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("reached"))

    eff_speed = entry.speed
    if isinstance(args.get("speed"), (int, float)) and float(args["speed"]) > 0:
        eff_speed = float(args["speed"])

    eff_stop = entry.stop
    if "stop" in args and args["stop"] is not None:
        eff_stop = StopCondition.parse(args["stop"])
    elif isinstance(args.get("keep_distance"), (int, float)):
        eff_stop = StopCondition("distance", max(1, int(args["keep_distance"])))
    elif isinstance(args.get("distance"), (int, float)):
        eff_stop = StopCondition("distance", max(1, int(args["distance"])))

    eff_offsets = entry.offsets
    raw_offs = args.get("offsets")
    if raw_offs is None and isinstance(args.get("offset"), (list, tuple)) and len(args["offset"]) == 2:
        raw_offs = [args["offset"]]
    if isinstance(raw_offs, list):
        parsed_offs: list[tuple[int, int]] = []
        for item in raw_offs:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                try:
                    parsed_offs.append((int(item[0]), int(item[1])))
                except (TypeError, ValueError):
                    pass
        if parsed_offs:
            eff_offsets = tuple(parsed_offs)

    eff_area = entry.area
    raw_area = args.get("area")
    if isinstance(raw_area, (list, tuple)) and len(raw_area) == 4:
        try:
            eff_area = (int(raw_area[0]), int(raw_area[1]), int(raw_area[2]), int(raw_area[3]))
        except (TypeError, ValueError):
            pass

    ignored = set(attachments.get(active.actor, ()))
    anchor_map = anchors or {}

    if entry.base == "hold":
        return MovementStepResult(next_step_at=round(now + 1.0, 4))

    if entry.base == "attach":
        is_detach = entry.detach or bool(args.get("detach")) or ("by" in args and args["by"] is None)
        if is_detach:
            target = active.target or (str(args.get("object")).strip() if args.get("object") else None)
            if target:
                for child_set in attachments.values():
                    child_set.discard(target)
            else:
                attachments.pop(active.actor, None)
            return MovementStepResult(finished=True, outcome=entry.outcome_name("detached"))
        target = active.target or (str(args.get("object")).strip() if args.get("object") else None)
        if not target:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("missing_target"))
        t_pos = board.find_actor(target)
        if t_pos is None:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("missing_target"))
        if chebyshev(pos, t_pos) <= 1:
            attachments.setdefault(active.actor, set()).add(target)
            board.remove(target)
            board.place(target, pos[0], pos[1])
            return MovementStepResult(finished=True, outcome=entry.outcome_name("attached"))
        goals = [
            (t_pos[0] + dr, t_pos[1] + dc)
            for dr, dc in DIRS_8
            if board.is_walkable(t_pos[0] + dr, t_pos[1] + dc, active.actor, mark_object_keys, ignored)
        ]
        path = board.shortest_path(active.actor, pos, goals, mark_object_keys, ignored)
        if not path:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("blocked"))
        nxt = path[0]
        dr, dc = nxt[0] - pos[0], nxt[1] - pos[1]
        dur = board.step_duration(active.actor, dr, dc, eff_speed)
        board.move_actor(active.actor, nxt, attachments)
        active.step_count += 1
        return MovementStepResult(
            moved=True, src=pos, dst=nxt, animation=entry.animation, duration_s=dur,
            next_step_at=round(now + dur, 4),
        )

    if entry.base == "random":
        candidates: list[tuple[int, int]] = []
        for dr, dc in DIRS_8:
            nr, nc = pos[0] + dr, pos[1] + dc
            if eff_area is not None:
                r0, c0, r1, c1 = eff_area
                if not (r0 <= nr <= r1 and c0 <= nc <= c1):
                    continue
            if board.is_walkable(nr, nc, active.actor, mark_object_keys, ignored):
                candidates.append((nr, nc))
        if not candidates:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("blocked"))
        nxt = _deterministic_pick(active.actor, active.step_count, now, candidates)
        dr, dc = nxt[0] - pos[0], nxt[1] - pos[1]
        dur = board.step_duration(active.actor, dr, dc, eff_speed)
        board.move_actor(active.actor, nxt, attachments)
        active.step_count += 1
        return MovementStepResult(
            moved=True, src=pos, dst=nxt, animation=entry.animation, duration_s=dur,
            next_step_at=round(now + dur, 4),
        )

    t_positions = _target_positions(board, active.target, anchor_map)
    if not t_positions:
        return MovementStepResult(finished=True, outcome=entry.outcome_name("missing_target"))

    cur_dist = min(chebyshev(pos, tp) for tp in t_positions)

    if entry.base == "toward":
        if eff_stop.kind == "arrived" and cur_dist == 0:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("reached"))
        if eff_stop.kind == "adjacent" and cur_dist <= 1:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("reached"))
        if eff_stop.kind == "distance" and cur_dist <= eff_stop.distance:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("reached"))

        if eff_stop.kind == "adjacent" or eff_stop.kind == "never":
            goals: list[tuple[int, int]] = []
            for tp in t_positions:
                for dr, dc in DIRS_8:
                    nr, nc = tp[0] + dr, tp[1] + dc
                    if board.is_walkable(nr, nc, active.actor, mark_object_keys, ignored):
                        goals.append((nr, nc))
                if board.is_walkable(tp[0], tp[1], active.actor, mark_object_keys, ignored):
                    goals.append(tp)
        elif eff_stop.kind == "distance":
            goals = []
            for r in range(board.rows):
                for c in range(board.cols):
                    if min(chebyshev((r, c), tp) for tp in t_positions) <= eff_stop.distance:
                        if board.is_walkable(r, c, active.actor, mark_object_keys, ignored):
                            goals.append((r, c))
        else:
            goals = [tp for tp in t_positions if board.is_walkable(tp[0], tp[1], active.actor, mark_object_keys, ignored)]
            if not goals:
                # If the target itself is rigid (e.g. a door), stop adjacent to it.
                for tp in t_positions:
                    for dr, dc in DIRS_8:
                        nr, nc = tp[0] + dr, tp[1] + dc
                        if board.is_walkable(nr, nc, active.actor, mark_object_keys, ignored):
                            goals.append((nr, nc))

        if pos in goals:
            if eff_stop.kind == "never":
                return MovementStepResult(next_step_at=round(now + 0.5, 4))
            return MovementStepResult(finished=True, outcome=entry.outcome_name("reached"))

        path = board.shortest_path(active.actor, pos, goals, mark_object_keys, ignored)
        if not path:
            if eff_stop.kind == "never":
                return MovementStepResult(next_step_at=round(now + 0.5, 4))
            return MovementStepResult(finished=True, outcome=entry.outcome_name("blocked"))
        nxt = path[0]
        dr, dc = nxt[0] - pos[0], nxt[1] - pos[1]
        dur = board.step_duration(active.actor, dr, dc, eff_speed)
        board.move_actor(active.actor, nxt, attachments)
        active.step_count += 1
        new_dist = min(chebyshev(nxt, tp) for tp in t_positions)
        reached = (
            (eff_stop.kind == "arrived" and (new_dist == 0 or (nxt in goals and not any(board.is_walkable(tp[0], tp[1], active.actor, mark_object_keys, ignored) for tp in t_positions))))
            or (eff_stop.kind == "adjacent" and new_dist <= 1)
            or (eff_stop.kind == "distance" and new_dist <= eff_stop.distance)
        )
        if reached:
            return MovementStepResult(
                moved=True, src=pos, dst=nxt, animation=entry.animation, duration_s=dur,
                finished=True, outcome=entry.outcome_name("reached"),
            )
        return MovementStepResult(
            moved=True, src=pos, dst=nxt, animation=entry.animation, duration_s=dur,
            next_step_at=round(now + dur, 4),
        )

    if entry.base == "away":
        target_d = eff_stop.distance if eff_stop.kind == "distance" else 4
        if eff_stop.kind != "never" and cur_dist >= target_d:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("reached"))
        best_tile: Optional[tuple[int, int]] = None
        best_score: tuple[int, int] = (cur_dist, -1)
        for dr, dc in DIRS_8:
            nr, nc = pos[0] + dr, pos[1] + dc
            if not board.is_walkable(nr, nc, active.actor, mark_object_keys, ignored):
                continue
            d = min(chebyshev((nr, nc), tp) for tp in t_positions)
            # Prefer greater distance, breaking ties by orthogonal (faster) steps.
            score = (d, 1 if (dr == 0 or dc == 0) else 0)
            if d > cur_dist and score > best_score:
                best_score = score
                best_tile = (nr, nc)
        if best_tile is None:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("no_progress"))
        dr, dc = best_tile[0] - pos[0], best_tile[1] - pos[1]
        dur = board.step_duration(active.actor, dr, dc, eff_speed)
        board.move_actor(active.actor, best_tile, attachments)
        active.step_count += 1
        new_dist = min(chebyshev(best_tile, tp) for tp in t_positions)
        if eff_stop.kind != "never" and new_dist >= target_d:
            return MovementStepResult(
                moved=True, src=pos, dst=best_tile, animation=entry.animation, duration_s=dur,
                finished=True, outcome=entry.outcome_name("reached"),
            )
        return MovementStepResult(
            moved=True, src=pos, dst=best_tile, animation=entry.animation, duration_s=dur,
            next_step_at=round(now + dur, 4),
        )

    if entry.base == "jump":
        offsets = eff_offsets or DIRS_8
        best_tile = None
        best_dist = cur_dist
        for dr, dc in offsets:
            nr, nc = pos[0] + dr, pos[1] + dc
            if not board.is_walkable(nr, nc, active.actor, mark_object_keys, ignored):
                continue
            d = min(chebyshev((nr, nc), tp) for tp in t_positions)
            if best_tile is None or d < best_dist:
                best_dist = d
                best_tile = (nr, nc)
        if best_tile is None:
            return MovementStepResult(finished=True, outcome=entry.outcome_name("blocked"))
        dur = board.step_duration(active.actor, 1, 0, eff_speed)
        board.move_actor(active.actor, best_tile, attachments)
        active.step_count += 1
        return MovementStepResult(
            moved=True, src=pos, dst=best_tile, animation=entry.animation, duration_s=dur,
            finished=True, outcome=entry.outcome_name("reached"),
        )

    return MovementStepResult(finished=True, outcome="unsupported base")
