"""Timeline primitives engine: deterministic execution of high-level primitives.

Code handles pathfinding, step timing, carrying, marks, wandering, and outcome/notice
emission. The model retains all meaning, combat, legality beyond walkability, and
narration. Used only when a Timeline level sets "Mode": "primitives".
"""

from __future__ import annotations

import copy
import heapq
import math
import random
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Optional

if TYPE_CHECKING:
    from core.engine.timeline import RoomState, TimelineConfig, TimelineEvent

DIRS: dict[str, tuple[int, int]] = {
    "north": (-1, 0),
    "south": (1, 0),
    "east": (0, 1),
    "west": (0, -1),
    "northeast": (-1, 1),
    "northwest": (-1, -1),
    "southeast": (1, 1),
    "southwest": (1, -1),
    "n": (-1, 0),
    "s": (1, 0),
    "e": (0, 1),
    "w": (0, -1),
    "ne": (-1, 1),
    "nw": (-1, -1),
    "se": (1, 1),
    "sw": (1, -1),
}

MOVEMENT_BASES = ("toward", "away", "random", "jump", "attach", "hold")
STEP_BASES = ("toward", "away", "random", "jump")

ENGINE_PRIMITIVE_KEYS = (
    "continue",
    "mark",
    "place",
    "remove",
    "set_state",
    "change_room",
    "cancel",
)

DEFAULT_MOVEMENT_LIBRARY: dict[str, dict[str, Any]] = {
    "move_to": {
        "base": "toward",
        "stop": "on",
        "animation": "walk",
        "description": "path over walkable cells toward a target object or tile (stop: 'on' or 'adjacent')",
    },
    "move_away": {
        "base": "away",
        "stop": "distance 3",
        "animation": "walk",
        "description": "move away from a target toward distance (or as far as possible)",
    },
    "follow": {
        "base": "toward",
        "stop": "never",
        "animation": "walk",
        "description": "keep near a target at keep_distance until cancelled",
    },
    "wander": {
        "base": "random",
        "stop": "never",
        "animation": "walk",
        "description": "idle random walkable steps inside an area (center+radius or tiles) at pace until cancelled",
    },
    "carry": {
        "base": "attach",
        "description": "object moves with its holder ('by': null releases it)",
    },
    "hold": {
        "base": "hold",
        "description": "stay in place for duration seconds (wind-ups, stances, cooldowns)",
    },
}

PRIMITIVE_KEYS = tuple(list(DEFAULT_MOVEMENT_LIBRARY.keys()) + list(ENGINE_PRIMITIVE_KEYS))
MOVEMENT_PRIMITIVES = ("move_to", "move_away", "follow", "wander")
VALID_SALIENCE = ("high", "normal", "ambient")

_DIRECTION_MAP: dict[str, tuple[int, int]] = {
    "n": (-1, 0), "north": (-1, 0), "up": (-1, 0),
    "s": (1, 0), "south": (1, 0), "down": (1, 0),
    "w": (0, -1), "west": (0, -1), "left": (0, -1),
    "e": (0, 1), "east": (0, 1), "right": (0, 1),
    "nw": (-1, -1), "northwest": (-1, -1),
    "ne": (-1, 1), "northeast": (-1, 1),
    "sw": (1, -1), "southwest": (1, -1),
    "se": (1, 1), "southeast": (1, 1),
}


def normalize_step_direction(raw: Any) -> Optional[tuple[int, int]]:
    """Parse a 1-tile step direction from [dr, dc] or a direction string."""
    if isinstance(raw, str):
        return _DIRECTION_MAP.get(raw.strip().lower())
    if isinstance(raw, (list, tuple)) and len(raw) == 2:
        try:
            dr, dc = int(raw[0]), int(raw[1])
        except (ValueError, TypeError):
            return None
        if dr in (-1, 0, 1) and dc in (-1, 0, 1) and (dr != 0 or dc != 0):
            return (dr, dc)
    if isinstance(raw, dict):
        if "dr" in raw and "dc" in raw:
            return normalize_step_direction([raw["dr"], raw["dc"]])
        if "dx" in raw and "dy" in raw:
            return normalize_step_direction([raw["dy"], raw["dx"]])
    return None


def _normalize_library_entry(raw: Any) -> Optional[dict[str, Any]]:
    if not isinstance(raw, dict):
        return None
    base = str(raw.get("base") or "").strip().lower()
    if base not in MOVEMENT_BASES:
        return None
    entry: dict[str, Any] = {"base": base}
    raw_speed = raw.get("speed")
    if isinstance(raw_speed, (int, float)) and float(raw_speed) > 0:
        entry["speed"] = float(raw_speed)
    raw_stop = raw.get("stop")
    if isinstance(raw_stop, str) and raw_stop.strip():
        entry["stop"] = raw_stop.strip().lower()
    raw_offsets = raw.get("offsets")
    if isinstance(raw_offsets, list):
        clean_offsets: list[list[int]] = []
        for item in raw_offsets:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                try:
                    dr, dc = int(item[0]), int(item[1])
                except (ValueError, TypeError):
                    continue
                if dr != 0 or dc != 0:
                    clean_offsets.append([dr, dc])
        if clean_offsets:
            entry["offsets"] = clean_offsets
    raw_area = raw.get("area")
    if isinstance(raw_area, dict) and raw_area:
        entry["area"] = copy.deepcopy(raw_area)
    raw_anim = raw.get("animation")
    if isinstance(raw_anim, str) and raw_anim.strip():
        entry["animation"] = raw_anim.strip().lower()
    elif base in STEP_BASES:
        entry["animation"] = "leap" if base == "jump" else "walk"
    raw_desc = raw.get("description")
    if isinstance(raw_desc, str) and raw_desc.strip():
        entry["description"] = raw_desc.strip()
    return entry


def resolve_movement_library(raw_lib: Any = None) -> dict[str, dict[str, Any]]:
    """Resolve a scene's movement library in KV-cache order: defaults -> realm -> region -> room."""
    resolved: dict[str, dict[str, Any]] = {
        k: copy.deepcopy(v) for k, v in DEFAULT_MOVEMENT_LIBRARY.items()
    }
    if not isinstance(raw_lib, dict) or not raw_lib:
        return resolved

    def _merge(block: Any) -> None:
        if not isinstance(block, dict):
            return
        for name, spec in block.items():
            key = str(name).strip()
            if not key or key in ENGINE_PRIMITIVE_KEYS:
                continue
            norm = _normalize_library_entry(spec)
            if norm is not None:
                resolved[key] = norm

    layered_keys = ("realm", "region", "room")
    if any(k in raw_lib and isinstance(raw_lib[k], dict) and "base" not in raw_lib[k] for k in layered_keys):
        for layer in layered_keys:
            _merge(raw_lib.get(layer))
    else:
        _merge(raw_lib)
    return resolved


def parse_stop_spec(raw_stop: Any) -> tuple[str, Optional[int]]:
    """Parse stop setting ('on'/'arrived', 'adjacent', 'distance N', 'never')."""
    s = str(raw_stop or "").strip().lower()
    if not s or s in ("on", "arrived"):
        return ("on", None)
    if s == "adjacent":
        return ("adjacent", None)
    if s == "never":
        return ("never", None)
    if s.startswith("distance"):
        parts = s.split()
        if len(parts) >= 2:
            try:
                return ("distance", max(1, int(parts[1])))
            except ValueError:
                pass
        return ("distance", 1)
    return ("on", None)


def normalize_salience(raw: Any) -> str:
    s = str(raw or "normal").strip().lower()
    return s if s in VALID_SALIENCE else "normal"


def parse_cell(cell: str) -> list[str]:
    return [t.strip() for t in str(cell or "").split(";") if t.strip()]


def format_cell(tokens: list[str]) -> str:
    return ";".join(tokens) if tokens else "Floor"


def cheb(a: tuple[int, int], b: tuple[int, int]) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


def find_object(grid: list[list[str]], obj_key: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for r, row in enumerate(grid):
        for c, cell in enumerate(row):
            if obj_key in parse_cell(cell):
                out.append((r, c))
    return out


def is_rigid(objects: dict[str, Any], obj_key: str) -> bool:
    if obj_key == "Wall":
        return True
    if obj_key in ("Floor", "DangerMark"):
        return False
    obj = objects.get(obj_key)
    if isinstance(obj, dict) and "RigidBody" in obj:
        return bool(obj["RigidBody"])
    return False


def actor_speed(objects: dict[str, Any], actor: str) -> float:
    obj = objects.get(actor)
    if isinstance(obj, dict):
        sp = obj.get("Speed")
        if isinstance(sp, (int, float)) and sp > 0:
            return float(sp)
    return 1.0


def shares_tile_allowed(objects: dict[str, Any], mover: str, other: str) -> bool:
    """Two rigid objects may share a tile only through structured carried_by or on_top_of."""
    if mover == other:
        return True
    m_obj = objects.get(mover)
    o_obj = objects.get(other)
    if isinstance(m_obj, dict):
        if m_obj.get("carried_by") == other or m_obj.get("on_top_of") == other:
            return True
    if isinstance(o_obj, dict):
        if o_obj.get("carried_by") == mover or o_obj.get("on_top_of") == mover:
            return True
    return False


def is_passable(
    objects: dict[str, Any],
    grid: list[list[str]],
    rc: tuple[int, int],
    mover: str,
) -> bool:
    r, c = rc
    if r < 0 or c < 0 or r >= len(grid) or c >= len(grid[r]):
        return False
    tokens = parse_cell(grid[r][c])
    if not tokens or tokens[0] == "Wall":
        return False
    if not is_rigid(objects, mover):
        return True
    for tok in tokens:
        if is_rigid(objects, tok) and not shares_tile_allowed(objects, mover, tok):
            return False
    return True


def rigid_occupants(
    objects: dict[str, Any],
    grid: list[list[str]],
    rc: tuple[int, int],
    mover: str,
) -> list[str]:
    r, c = rc
    if r < 0 or c < 0 or r >= len(grid) or c >= len(grid[r]):
        return ["bounds"]
    tokens = parse_cell(grid[r][c])
    if not tokens or tokens[0] == "Wall":
        return ["Wall"]
    return [
        tok
        for tok in tokens
        if is_rigid(objects, tok) and not shares_tile_allowed(objects, mover, tok)
    ]


def neighbors(grid: list[list[str]], rc: tuple[int, int]) -> list[tuple[tuple[int, int], float]]:
    r, c = rc
    rows = len(grid)
    out: list[tuple[tuple[int, int], float]] = []
    for dr in (-1, 0, 1):
        for dc in (-1, 0, 1):
            if dr == 0 and dc == 0:
                continue
            nr, nc = r + dr, c + dc
            if 0 <= nr < rows and 0 <= nc < len(grid[nr]):
                weight = 2.0 if (dr != 0 and dc != 0) else 1.0
                out.append(((nr, nc), weight))
    return out


def dijkstra_path(
    objects: dict[str, Any],
    grid: list[list[str]],
    start: tuple[int, int],
    goals: list[tuple[int, int]],
    mover: str,
) -> Optional[list[tuple[int, int]]]:
    goal_set = set(goals)
    if start in goal_set:
        return [start]
    pq: list[tuple[float, tuple[int, int]]] = [(0.0, start)]
    dist: dict[tuple[int, int], float] = {start: 0.0}
    prev: dict[tuple[int, int], tuple[int, int]] = {}
    while pq:
        d, u = heapq.heappop(pq)
        if d > dist.get(u, math.inf) + 1e-9:
            continue
        if u in goal_set:
            path = [u]
            while u in prev:
                u = prev[u]
                path.append(u)
            path.reverse()
            return path
        for v, w in neighbors(grid, u):
            if not is_passable(objects, grid, v, mover):
                continue
            nd = d + w
            if nd + 1e-9 < dist.get(v, math.inf):
                dist[v] = nd
                prev[v] = u
                heapq.heappush(pq, (nd, v))
    return None


def reachable_cells(
    objects: dict[str, Any],
    grid: list[list[str]],
    start: tuple[int, int],
    mover: str,
) -> dict[tuple[int, int], int]:
    seen: dict[tuple[int, int], int] = {start: 0}
    frontier = [start]
    while frontier:
        nf: list[tuple[int, int]] = []
        for u in frontier:
            for v, _ in neighbors(grid, u):
                if v not in seen and is_passable(objects, grid, v, mover):
                    seen[v] = seen[u] + 1
                    nf.append(v)
        frontier = nf
    return seen


def target_cells(grid: list[list[str]], target: Any) -> list[tuple[int, int]]:
    if isinstance(target, (list, tuple)) and len(target) == 2:
        try:
            r, c = int(target[0]), int(target[1])
            if 0 <= r < len(grid) and 0 <= c < len(grid[r]):
                return [(r, c)]
        except (ValueError, TypeError):
            return []
        return []
    if isinstance(target, str) and target.strip():
        return find_object(grid, target.strip())
    return []


def adjacent_cells(grid: list[list[str]], cells: list[tuple[int, int]]) -> set[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    rows = len(grid)
    for r, c in cells:
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                nr, nc = r + dr, c + dc
                if 0 <= nr < rows and 0 <= nc < len(grid[nr]):
                    out.add((nr, nc))
    return out


def move_actor_on_grid(
    objects: dict[str, Any],
    grid: list[list[str]],
    actor: str,
    src: tuple[int, int],
    dst: tuple[int, int],
) -> None:
    """Move actor and any objects with carried_by == actor from src to dst."""
    carried = [
        k for k, v in objects.items()
        if isinstance(v, dict) and v.get("carried_by") == actor
    ]
    movers = [actor] + carried
    src_tokens = parse_cell(grid[src[0]][src[1]])
    for m in movers:
        if m in src_tokens:
            src_tokens.remove(m)
    grid[src[0]][src[1]] = format_cell(src_tokens)

    dst_tokens = parse_cell(grid[dst[0]][dst[1]])
    for m in movers:
        if m not in dst_tokens:
            dst_tokens.append(m)
    grid[dst[0]][dst[1]] = format_cell(dst_tokens)


def compute_mark_tiles(
    grid: list[list[str]],
    objects: dict[str, Any],
    actor: str,
    spec: dict[str, Any],
) -> list[tuple[int, int]]:
    rows = len(grid)
    if rows == 0:
        return []
    cols = len(grid[0])

    def _origin(o: Any) -> Optional[tuple[int, int]]:
        if isinstance(o, (list, tuple)) and len(o) == 2:
            try:
                return (int(o[0]), int(o[1]))
            except (ValueError, TypeError):
                return None
        if isinstance(o, str) and o.strip():
            pos = find_object(grid, o.strip())
            return pos[0] if pos else None
        pos = find_object(grid, actor)
        return pos[0] if pos else None

    shape = str(spec.get("shape") or "").strip().lower()
    if not shape:
        if spec.get("tiles"):
            shape = "tiles"
        elif spec.get("radius") is not None:
            shape = "radius"
        elif spec.get("direction") is not None:
            shape = "cone"
        else:
            shape = "tiles"

    tiles: list[tuple[int, int]] = []
    if shape == "tiles":
        for item in spec.get("tiles") or []:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                try:
                    r, c = int(item[0]), int(item[1])
                    if 0 <= r < rows and 0 <= c < cols:
                        tiles.append((r, c))
                except (ValueError, TypeError):
                    continue
    elif shape == "radius":
        o = _origin(spec.get("origin", spec.get("center")))
        rad = int(spec.get("radius", 0) or 0)
        if o is not None:
            for r in range(o[0] - rad, o[0] + rad + 1):
                for c in range(o[1] - rad, o[1] + rad + 1):
                    if 0 <= r < rows and 0 <= c < cols and parse_cell(grid[r][c])[0] != "Wall":
                        tiles.append((r, c))
    elif shape in ("cone", "line"):
        o = _origin(spec.get("origin"))
        raw_dir = spec.get("direction", "south")
        if isinstance(raw_dir, str):
            d = DIRS.get(raw_dir.strip().lower(), (1, 0))
        elif isinstance(raw_dir, (list, tuple)) and len(raw_dir) == 2:
            d = (int(raw_dir[0]), int(raw_dir[1]))
        else:
            d = (1, 0)
        length = max(1, int(spec.get("length", 1) or 1))
        width = spec.get("width")
        if o is not None:
            for i in range(1, length + 1):
                cr, cc = o[0] + d[0] * i, o[1] + d[1] * i
                if shape == "line":
                    tiles.append((cr, cc))
                    continue
                spread = i // 2 if width is None else max(0, int(width) // 2)
                for s in range(-spread, spread + 1):
                    if d[0] != 0 and d[1] == 0:
                        tiles.append((cr, cc + s))
                    elif d[1] != 0 and d[0] == 0:
                        tiles.append((cr + s, cc))
                    else:
                        tiles.append((cr, cc + s))
                        tiles.append((cr + s, cc))
            tiles = [
                (r, c)
                for (r, c) in tiles
                if 0 <= r < rows and 0 <= c < cols and parse_cell(grid[r][c])[0] != "Wall"
            ]

    seen: set[tuple[int, int]] = set()
    uniq: list[tuple[int, int]] = []
    for rc in tiles:
        if rc not in seen:
            seen.add(rc)
            uniq.append(rc)
    return uniq


def compute_wander_area(spec: dict[str, Any], current_pos: tuple[int, int]) -> set[tuple[int, int]]:
    """Parse wander area: prefers {center: [r, c], radius: N} or {tiles: [[r, c], ...]}.

    Also accepts fallback {area: [r, c], radius: N} or {area: [[r, c], ...]}.
    """
    tiles = spec.get("tiles")
    if isinstance(tiles, list) and tiles:
        out = set()
        for item in tiles:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                try:
                    out.add((int(item[0]), int(item[1])))
                except (ValueError, TypeError):
                    continue
        if out:
            return out

    center = spec.get("center")
    radius = spec.get("radius")
    if isinstance(center, (list, tuple)) and len(center) == 2:
        try:
            cr, cc = int(center[0]), int(center[1])
            rad = max(1, int(radius if radius is not None else 2))
            return {
                (r, c)
                for r in range(cr - rad, cr + rad + 1)
                for c in range(cc - rad, cc + rad + 1)
            }
        except (ValueError, TypeError):
            pass

    area = spec.get("area")
    if isinstance(area, list) and area:
        if isinstance(area[0], (list, tuple)):
            if len(area) == 1 and radius is not None and len(area[0]) == 2:
                try:
                    cr, cc = int(area[0][0]), int(area[0][1])
                    rad = max(1, int(radius))
                    return {
                        (r, c)
                        for r in range(cr - rad, cr + rad + 1)
                        for c in range(cc - rad, cc + rad + 1)
                    }
                except (ValueError, TypeError):
                    pass
            out = set()
            for item in area:
                if isinstance(item, (list, tuple)) and len(item) == 2:
                    try:
                        out.add((int(item[0]), int(item[1])))
                    except (ValueError, TypeError):
                        continue
            if out:
                return out
        elif len(area) == 2:
            try:
                cr, cc = int(area[0]), int(area[1])
                rad = max(1, int(radius if radius is not None else 2))
                return {
                    (r, c)
                    for r in range(cr - rad, cr + rad + 1)
                    for c in range(cc - rad, cc + rad + 1)
                }
            except (ValueError, TypeError):
                pass

    if radius is not None:
        try:
            rad = max(1, int(radius))
            cr, cc = current_pos
            return {
                (r, c)
                for r in range(cr - rad, cr + rad + 1)
                for c in range(cc - rad, cc + rad + 1)
            }
        except (ValueError, TypeError):
            pass

    return set()


@dataclass
class ActivePrimitive:
    actor: str
    kind: str  # library entry name (e.g. move_to, scurry, slither, leap, hold)
    spec: dict[str, Any]
    started_at: float
    command_id: Optional[str] = None
    base: str = ""  # toward, away, random, jump, hold
    animation: str = "walk"
    speed_mult: float = 1.0
    stop_spec: str = ""
    offsets: list[tuple[int, int]] = field(default_factory=list)
    default_area: Optional[dict[str, Any]] = None
    next_step_at: Optional[float] = None
    pending_step: Optional[tuple[tuple[int, int], tuple[int, int], bool]] = None
    step_duration: float = 0.0
    start_dist: Optional[int] = None
    partial: bool = False
    waiting: bool = False
    end_at: Optional[float] = None

    def summary(self) -> str:
        if self.base == "toward":
            if self.stop_spec == "never":
                return f"{self.kind} target={self.spec.get('target')} keep_distance={self.spec.get('keep_distance', 1)}"
            return f"{self.kind} target={self.spec.get('target')} stop={self.spec.get('stop', self.stop_spec or 'on')}"
        if self.base == "away":
            return f"{self.kind} from={self.spec.get('from', self.spec.get('target'))} distance={self.spec.get('distance', self.stop_spec)}"
        if self.base == "random":
            if "center" in self.spec:
                return f"{self.kind} center={self.spec.get('center')} radius={self.spec.get('radius', 2)} pace={self.spec.get('pace', 'speed')}"
            if "tiles" in self.spec:
                return f"{self.kind} tiles={len(self.spec.get('tiles') or [])} pace={self.spec.get('pace', 'speed')}"
            return f"{self.kind} {self.spec}"
        if self.base == "jump":
            return f"{self.kind} target={self.spec.get('target', self.spec.get('offset'))}"
        if self.base == "hold" or self.kind == "hold":
            return f"{self.kind} until={self.end_at:.1f}s" if self.end_at is not None else self.kind
        return f"{self.kind} {self.spec}"


@dataclass
class ActiveMark:
    marker: str
    tiles: list[tuple[int, int]]
    clear_at: Optional[float]
    actor: str
    shape: str = "tiles"


@dataclass
class InboxOutcome:
    at: float
    actor: str
    primitive: str
    outcome: str
    tile: Optional[list[int]] = None
    by: Optional[list[str]] = None
    target: Optional[Any] = None
    command_id: Optional[str] = None
    detail: Optional[str] = None
    delivered: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "at": round(self.at, 1),
            "actor": self.actor,
            "primitive": self.primitive,
            "outcome": self.outcome,
        }
        if self.tile is not None:
            d["tile"] = list(self.tile)
        if self.by:
            d["by"] = list(self.by)
        if self.target is not None:
            d["target"] = self.target
        if self.command_id:
            d["command_id"] = self.command_id
        if self.detail:
            d["detail"] = self.detail
        return d


@dataclass
class InboxNotice:
    at: float
    kind: str  # adjacent, entered_mark, actor_left_room, etc.
    actor: Optional[str] = None
    target: Optional[str] = None
    tile: Optional[list[int]] = None
    detail: str = ""
    wake: bool = True
    delivered: bool = False

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"at": round(self.at, 1), "kind": self.kind}
        if self.actor:
            d["actor"] = self.actor
        if self.target:
            d["target"] = self.target
        if self.tile is not None:
            d["tile"] = list(self.tile)
        if self.detail:
            d["detail"] = self.detail
        return d


@dataclass
class PrimitiveEvent:
    id: str
    at: float
    actor: str
    command_id: Optional[str] = None
    primitive_kind: Optional[str] = None
    primitive_spec: Any = None
    narrate: str | dict[str, str] = ""
    salience: str = "normal"
    closing_status: str = ""
    dangerous: bool = False
    perceivers: list[str] = field(default_factory=lambda: ["all"])
    ending_status: dict[str, Any] = field(default_factory=dict)
    cross_room: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    def summary_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"at": round(self.at, 1), "actor": self.actor}
        if self.command_id:
            d["command_id"] = self.command_id
        if self.primitive_kind:
            d[self.primitive_kind] = self.primitive_spec
        if self.narrate:
            txt = self.narrate if isinstance(self.narrate, str) else str(self.narrate)
            d["narrate"] = txt[:100]
            if self.salience != "normal":
                d["salience"] = self.salience
        return d


def living_creatures_on_board(objects: dict[str, Any], grid: list[list[str]], players: set[str]) -> list[str]:
    """Return non-player actors on the board that have a structured Speed and are not carried."""
    creatures: list[str] = []
    for k, v in objects.items():
        if k in players or not isinstance(v, dict):
            continue
        if v.get("carried_by"):
            continue
        sp = v.get("Speed")
        if isinstance(sp, (int, float)) and sp > 0:
            if find_object(grid, k):
                creatures.append(k)
    return sorted(creatures)


class RoomPrimitivesState:
    """Per-room runtime state for primitives mode."""

    def __init__(self, seed: int = 17, movement_library: Optional[dict[str, dict[str, Any]]] = None):
        self.movement_library: dict[str, dict[str, Any]] = (
            copy.deepcopy(movement_library) if movement_library is not None else resolve_movement_library(None)
        )
        self.actor_busy_until: dict[str, float] = {}
        self.active: dict[str, ActivePrimitive] = {}
        self.marks: list[ActiveMark] = []
        self.pending_events: list[PrimitiveEvent] = []
        self.outcomes: list[InboxOutcome] = []
        self.notices: list[InboxNotice] = []
        self.rng: random.Random = random.Random(seed)
        self._prev_adjacent_pairs: set[tuple[str, str]] = set()
        self._prev_marked_players: set[str] = set()
        self.recent_latencies: list[float] = []
        self.last_call_finished_at: float = -10.0

    def record_latency(self, latency_s: float) -> None:
        self.recent_latencies.append(max(0.0, float(latency_s)))
        if len(self.recent_latencies) > 15:
            self.recent_latencies = self.recent_latencies[-15:]

    def adaptive_cutoff_s(self, cfg: "TimelineConfig") -> float:
        base = cfg.primitives_cutoff_s
        if len(self.recent_latencies) < 3:
            return base
        s = sorted(self.recent_latencies)
        idx = min(len(s) - 1, int(math.ceil(0.9 * len(s))) - 1)
        p90 = s[idx]
        est = p90 + 0.4
        return round(min(cfg.primitives_cutoff_max_s, max(cfg.primitives_cutoff_min_s, est)), 2)

    def has_wake_items(self) -> bool:
        if any(not o.delivered for o in self.outcomes):
            return True
        if any(n.wake and not n.delivered for n in self.notices):
            return True
        return False

    def drain_undelivered(self) -> tuple[list[InboxOutcome], list[InboxNotice]]:
        outs = [o for o in self.outcomes if not o.delivered]
        for o in outs:
            o.delivered = True
        nots = [n for n in self.notices if n.wake and not n.delivered]
        for n in nots:
            n.delivered = True
        if len(self.outcomes) > 40:
            self.outcomes = self.outcomes[-40:]
        if len(self.notices) > 40:
            self.notices = self.notices[-40:]
        return outs, nots

    def replace_actor_outbox(self, actor: str, cutoff: float) -> None:
        self.pending_events = [
            ev for ev in self.pending_events
            if not (ev.actor == actor and ev.at >= cutoff - 1e-9)
        ]

    def add_events(self, events: list[PrimitiveEvent], cutoff: float, replaced_actors: Optional[set[str]] = None) -> int:
        if replaced_actors is None:
            replaced_actors = set()
        added = 0
        for ev in events:
            if ev.actor and ev.actor not in replaced_actors:
                self.replace_actor_outbox(ev.actor, cutoff)
                replaced_actors.add(ev.actor)
            self.pending_events.append(ev)
            added += 1
        self.pending_events.sort(key=lambda e: e.at)
        return added

    def _emit_outcome(
        self,
        now: float,
        actor: str,
        primitive: str,
        outcome: str,
        *,
        tile: Optional[tuple[int, int]] = None,
        by: Optional[list[str]] = None,
        target: Optional[Any] = None,
        command_id: Optional[str] = None,
        detail: Optional[str] = None,
    ) -> None:
        self.outcomes.append(
            InboxOutcome(
                at=round(now, 2),
                actor=actor,
                primitive=primitive,
                outcome=outcome,
                tile=list(tile) if tile is not None else None,
                by=list(by) if by else None,
                target=target,
                command_id=command_id,
                detail=detail,
            )
        )

    def _entry_for(self, kind: Optional[str]) -> Optional[dict[str, Any]]:
        if not kind:
            return None
        return self.movement_library.get(kind)

    def _goals_for(
        self,
        objects: dict[str, Any],
        grid: list[list[str]],
        actor: str,
        ap: ActivePrimitive,
    ) -> tuple[Optional[list[tuple[int, int]]], Optional[str]]:
        here = find_object(grid, actor)
        if not here:
            return None, "actor_not_on_board"
        pos = here[0]
        base = ap.base
        v = ap.spec
        stop_kind, stop_dist = parse_stop_spec(v.get("stop") or ap.stop_spec)

        if base == "toward":
            tgt = v.get("target")
            tc = target_cells(grid, tgt)
            if not tc:
                return None, "lost_target" if stop_kind == "never" else "target_gone"
            if stop_kind == "never":
                keep = int(v.get("keep_distance", 1) if v.get("keep_distance") is not None else 1)
                if keep > 0 and min(cheb(pos, x) for x in tc) <= keep:
                    return [pos], None
                goals: list[tuple[int, int]] = []
                for r in range(len(grid)):
                    for c in range(len(grid[r])):
                        d = min(cheb((r, c), x) for x in tc)
                        if keep == 0:
                            if d == 0 and is_passable(objects, grid, (r, c), actor):
                                goals.append((r, c))
                        elif 0 < d <= keep and (is_passable(objects, grid, (r, c), actor) or (r, c) == pos):
                            goals.append((r, c))
                return goals, None
            if stop_kind == "distance" and stop_dist is not None:
                if min(cheb(pos, x) for x in tc) <= stop_dist:
                    return [pos], None
                goals = []
                for r in range(len(grid)):
                    for c in range(len(grid[r])):
                        d = min(cheb((r, c), x) for x in tc)
                        if 0 < d <= stop_dist and (is_passable(objects, grid, (r, c), actor) or (r, c) == pos):
                            goals.append((r, c))
                return goals, None
            if stop_kind == "adjacent":
                adj = [g for g in adjacent_cells(grid, tc) if is_passable(objects, grid, g, actor) or g == pos]
                if pos in adj:
                    return [pos], None
                return adj, None
            if pos in tc:
                return [pos], None
            passable_tc = [g for g in tc if is_passable(objects, grid, g, actor)]
            return passable_tc, None

        if base == "away":
            src = v.get("from") if v.get("from") is not None else v.get("target")
            tc = target_cells(grid, src)
            if not tc:
                return [pos], None
            cur = min(cheb(pos, x) for x in tc)
            if ap.start_dist is None:
                ap.start_dist = cur
            default_dist = stop_dist if (stop_kind == "distance" and stop_dist is not None) else 1
            dist = int(v.get("distance") or default_dist)
            if cur >= dist:
                return [pos], None
            reach = reachable_cells(objects, grid, pos, actor)
            good = [rc for rc in reach if min(cheb(rc, x) for x in tc) >= dist]
            if good:
                return good, None
            best = max(min(cheb(rc, x) for x in tc) for rc in reach)
            if best <= cur:
                if cur > (ap.start_dist if ap.start_dist is not None else cur):
                    ap.partial = True
                    return [pos], None
                return None, "cornered"
            ap.partial = True
            return [rc for rc in reach if min(cheb(rc, x) for x in tc) == best], None

        return None, "unknown"

    def _plan_next(
        self,
        objects: dict[str, Any],
        grid: list[list[str]],
        actor: str,
        ap: ActivePrimitive,
        now: float,
        emit_outcomes: bool = True,
    ) -> None:
        here_list = find_object(grid, actor)
        if not here_list:
            ap.next_step_at = None
            return
        pos = here_list[0]
        sp = actor_speed(objects, actor) / max(0.1, float(ap.speed_mult or 1.0))

        if ap.base == "random":
            area_spec = dict(ap.default_area or {})
            area_spec.update(ap.spec)
            area = compute_wander_area(area_spec, pos)
            opts = [
                n for n, _ in neighbors(grid, pos)
                if is_passable(objects, grid, n, actor) and (not area or n in area)
            ]
            pace = sp
            raw_pace = ap.spec.get("pace")
            if isinstance(raw_pace, (int, float)) and raw_pace > 0:
                pace = float(raw_pace) / max(0.1, float(ap.speed_mult or 1.0))
            if not opts:
                ap.pending_step = None
                ap.next_step_at = round(now + pace, 2)
                return
            nxt = self.rng.choice(opts)
            diag = nxt[0] != pos[0] and nxt[1] != pos[1]
            dur = round(pace * (2.0 if diag else 1.0), 2)
            ap.pending_step = (pos, nxt, diag)
            ap.step_duration = dur
            ap.next_step_at = round(now + dur, 2)
            ap.waiting = False
            return

        if ap.base == "jump":
            if ap.partial:
                if emit_outcomes:
                    self._emit_outcome(
                        now, actor, ap.kind, "arrived",
                        tile=pos,
                        target=ap.spec.get("target") or ap.spec.get("offset"),
                        command_id=ap.command_id,
                    )
                ap.next_step_at = None
                self.active.pop(actor, None)
                return
            rows = len(grid)
            cols = len(grid[0]) if rows else 0
            offsets = list(ap.offsets)
            req_offset = ap.spec.get("offset")
            if isinstance(req_offset, (list, tuple)) and len(req_offset) == 2:
                try:
                    pair = (int(req_offset[0]), int(req_offset[1]))
                    if not offsets or pair in offsets:
                        offsets = [pair]
                except (ValueError, TypeError):
                    pass
            candidates: list[tuple[int, int]] = []
            for dr, dc in offsets:
                nr, nc = pos[0] + dr, pos[1] + dc
                if 0 <= nr < rows and 0 <= nc < cols and is_passable(objects, grid, (nr, nc), actor):
                    candidates.append((nr, nc))
            if not candidates:
                if emit_outcomes:
                    self._emit_outcome(
                        now, actor, ap.kind, "blocked",
                        tile=pos,
                        target=ap.spec.get("target") or ap.spec.get("offset"),
                        command_id=ap.command_id,
                    )
                ap.next_step_at = None
                self.active.pop(actor, None)
                return
            tgt = ap.spec.get("target")
            tc = target_cells(grid, tgt) if tgt is not None else []
            if tc:
                nxt = min(candidates, key=lambda rc: (min(cheb(rc, x) for x in tc), abs(rc[0] - tc[0][0]) + abs(rc[1] - tc[0][1])))
            else:
                nxt = self.rng.choice(candidates)
            dur = round(sp, 2)
            ap.pending_step = (pos, nxt, False)
            ap.step_duration = dur
            ap.next_step_at = round(now + dur, 2)
            ap.partial = True
            ap.waiting = False
            return

        stop_kind, _ = parse_stop_spec(ap.spec.get("stop") or ap.stop_spec)
        is_ongoing = (ap.base == "toward" and stop_kind == "never")

        goals, err = self._goals_for(objects, grid, actor, ap)
        if err:
            if emit_outcomes:
                self._emit_outcome(
                    now, actor, ap.kind, err,
                    tile=pos,
                    target=ap.spec.get("target") or ap.spec.get("from"),
                    command_id=ap.command_id,
                )
            ap.next_step_at = None
            self.active.pop(actor, None)
            return

        if not goals:
            outcome = "cornered" if ap.base == "away" else "blocked"
            if emit_outcomes:
                self._emit_outcome(
                    now, actor, ap.kind, outcome,
                    tile=pos,
                    target=ap.spec.get("target") or ap.spec.get("from"),
                    command_id=ap.command_id,
                )
            if is_ongoing:
                ap.waiting = True
                ap.next_step_at = round(now + sp, 2)
            else:
                ap.next_step_at = None
                self.active.pop(actor, None)
            return

        if pos in set(goals):
            if is_ongoing:
                ap.waiting = True
                ap.next_step_at = round(now + sp, 2)
                return
            outcome = "arrived" if ap.base == "toward" else ("safe_as_far_as_possible" if ap.partial else "safe")
            if emit_outcomes:
                self._emit_outcome(
                    now, actor, ap.kind, outcome,
                    tile=pos,
                    target=ap.spec.get("target") or ap.spec.get("from"),
                    command_id=ap.command_id,
                )
            ap.next_step_at = None
            self.active.pop(actor, None)
            return

        path = dijkstra_path(objects, grid, pos, goals, actor)
        if not path or len(path) < 2:
            outcome = "cornered" if ap.base == "away" else "blocked"
            if emit_outcomes:
                self._emit_outcome(
                    now, actor, ap.kind, outcome,
                    tile=pos,
                    target=ap.spec.get("target") or ap.spec.get("from"),
                    command_id=ap.command_id,
                )
            if is_ongoing:
                ap.waiting = True
                ap.next_step_at = round(now + sp, 2)
            else:
                ap.next_step_at = None
                self.active.pop(actor, None)
            return

        nxt = path[1]
        diag = nxt[0] != pos[0] and nxt[1] != pos[1]
        dur = round(sp * (2.0 if diag else 1.0), 2)
        ap.pending_step = (pos, nxt, diag)
        ap.step_duration = dur
        ap.next_step_at = round(now + dur, 2)
        ap.waiting = False

    def _start_primitive_event(
        self,
        objects: dict[str, Any],
        grid: list[list[str]],
        ev: PrimitiveEvent,
        now: float,
        emit_outcomes: bool = True,
    ) -> Optional["TimelineEvent"]:
        from core.engine.timeline import TimelineEvent

        actor = ev.actor
        k = ev.primitive_kind
        v = ev.primitive_spec
        lib_entry = self._entry_for(k)
        lib_base = str(lib_entry.get("base") or "") if lib_entry else ""

        # A new command for an actor replaces that actor's ongoing primitive from the cutoff.
        if (
            k != "continue"
            and ev.command_id
            and actor in self.active
            and self.active[actor].command_id != ev.command_id
        ):
            self.active.pop(actor, None)

        if lib_entry is not None and lib_base in STEP_BASES:
            spec = v if isinstance(v, dict) else ({"from": v} if lib_base == "away" else {"target": v})
            offsets = [
                (int(o[0]), int(o[1]))
                for o in (lib_entry.get("offsets") or [])
                if isinstance(o, (list, tuple)) and len(o) == 2
            ]
            ap = ActivePrimitive(
                actor=actor,
                kind=str(k),
                spec=copy.deepcopy(spec),
                started_at=now,
                command_id=ev.command_id,
                base=lib_base,
                animation=str(lib_entry.get("animation") or ("leap" if lib_base == "jump" else "walk")),
                speed_mult=float(lib_entry.get("speed") or 1.0),
                stop_spec=str(lib_entry.get("stop") or ""),
                offsets=offsets,
                default_area=copy.deepcopy(lib_entry.get("area")) if isinstance(lib_entry.get("area"), dict) else None,
            )
            self.active[actor] = ap
            self._plan_next(objects, grid, actor, ap, now, emit_outcomes=emit_outcomes)

        elif lib_entry is not None and lib_base == "hold":
            dur = 0.0
            if isinstance(v, dict):
                dur = float(v.get("duration", 0) or 0)
            elif isinstance(v, (int, float)):
                dur = float(v)
            if dur > 0:
                self.active[actor] = ActivePrimitive(
                    actor=actor,
                    kind=str(k),
                    spec={"duration": dur},
                    started_at=now,
                    command_id=ev.command_id,
                    base="hold",
                    end_at=round(now + dur, 2),
                )
            else:
                self.active.pop(actor, None)

        elif k == "cancel":
            who = v.get("actor", actor) if isinstance(v, dict) else (v if isinstance(v, str) else actor)
            self.active.pop(who, None)

        elif k == "continue":
            pass

        elif lib_entry is not None and lib_base == "attach":
            if isinstance(v, dict):
                obj_key = v.get("object")
                holder = v.get("by")
                if isinstance(obj_key, str) and obj_key in objects and isinstance(objects[obj_key], dict):
                    if holder:
                        objects[obj_key]["carried_by"] = str(holder)
                        self.active.pop(obj_key, None)
                        for rc in find_object(grid, obj_key):
                            toks = parse_cell(grid[rc[0]][rc[1]])
                            if obj_key in toks:
                                toks.remove(obj_key)
                                grid[rc[0]][rc[1]] = format_cell(toks)
                        hp = find_object(grid, str(holder))
                        if hp:
                            hr, hc = hp[0]
                            toks = parse_cell(grid[hr][hc])
                            if obj_key not in toks:
                                toks.append(obj_key)
                                grid[hr][hc] = format_cell(toks)
                    else:
                        objects[obj_key].pop("carried_by", None)

        elif k == "mark":
            spec = v if isinstance(v, dict) else {}
            marker = str(spec.get("marker") or "DangerMark")
            tiles = compute_mark_tiles(grid, objects, actor, spec)
            for r, c in tiles:
                toks = parse_cell(grid[r][c])
                if marker not in toks:
                    toks.insert(1, marker)
                    grid[r][c] = format_cell(toks)
            dur = spec.get("duration")
            clear_at = round(now + float(dur), 2) if isinstance(dur, (int, float)) and dur > 0 else None
            self.marks.append(ActiveMark(marker=marker, tiles=tiles, clear_at=clear_at, actor=actor, shape=str(spec.get("shape") or "tiles")))

        elif k == "place":
            if isinstance(v, dict):
                obj_key = v.get("object")
                tile = v.get("tile")
                if isinstance(obj_key, str) and isinstance(tile, (list, tuple)) and len(tile) == 2:
                    r, c = int(tile[0]), int(tile[1])
                    if 0 <= r < len(grid) and 0 <= c < len(grid[r]):
                        for rc in find_object(grid, obj_key):
                            toks = parse_cell(grid[rc[0]][rc[1]])
                            if obj_key in toks:
                                toks.remove(obj_key)
                                grid[rc[0]][rc[1]] = format_cell(toks)
                        toks = parse_cell(grid[r][c])
                        if obj_key not in toks:
                            toks.append(obj_key)
                            grid[r][c] = format_cell(toks)

        elif k == "remove":
            obj_key = v.get("object") if isinstance(v, dict) else (v if isinstance(v, str) else None)
            if isinstance(obj_key, str):
                self.active.pop(obj_key, None)
                for rc in find_object(grid, obj_key):
                    toks = parse_cell(grid[rc[0]][rc[1]])
                    if obj_key in toks:
                        toks.remove(obj_key)
                        grid[rc[0]][rc[1]] = format_cell(toks)

        elif k == "set_state":
            if isinstance(v, dict):
                for ok, ov in v.items():
                    if ov is None:
                        objects.pop(ok, None)
                        self.active.pop(ok, None)
                        for rc in find_object(grid, ok):
                            toks = parse_cell(grid[rc[0]][rc[1]])
                            if ok in toks:
                                toks.remove(ok)
                                grid[rc[0]][rc[1]] = format_cell(toks)
                    elif isinstance(ov, dict):
                        if ok in objects and isinstance(objects[ok], dict):
                            objects[ok].update(ov)
                        else:
                            objects[ok] = copy.deepcopy(ov)

        elif k == "change_room":
            if emit_outcomes:
                self.notices.append(
                    InboxNotice(
                        at=round(now, 2),
                        kind="actor_left_room",
                        actor=actor,
                        detail=f"{actor} left the room",
                        wake=True,
                    )
                )
            self.active.pop(actor, None)

        ending = copy.deepcopy(ev.ending_status)
        if k == "change_room" and isinstance(v, dict):
            ending.update(v)

        if not (ev.narrate or ev.closing_status or ending or ev.cross_room or k in ("mark", "place", "remove", "set_state", "carry", "change_room")):
            return None

        return TimelineEvent(
            id=ev.id,
            at=now,
            kind="intent",
            actor=actor,
            perceivers=list(ev.perceivers),
            narration=ev.narrate,
            salience=ev.salience,
            ending_status=ending,
            cross_room=copy.deepcopy(ev.cross_room),
            source_command_ids=[ev.command_id] if ev.command_id else [],
            source_call_type="primitives",  # type: ignore[arg-type]
            dangerous=ev.dangerous,
            closing_status=ev.closing_status,
        )

    def _check_key_notices(self, room: "RoomState", now: float) -> None:
        creatures = living_creatures_on_board(room.objects, room.grid, room.players)
        cur_adj: set[tuple[str, str]] = set()
        for p in sorted(room.players):
            p_pos = find_object(room.grid, p)
            if not p_pos:
                continue
            pr, pc = p_pos[0]
            for cr in creatures:
                c_pos = find_object(room.grid, cr)
                if not c_pos:
                    continue
                if cheb((pr, pc), c_pos[0]) <= 1:
                    pair = (p, cr)
                    cur_adj.add(pair)
                    if pair not in self._prev_adjacent_pairs:
                        self.notices.append(
                            InboxNotice(
                                at=round(now, 2),
                                kind="adjacent",
                                actor=p,
                                target=cr,
                                tile=[pr, pc],
                                detail=f"{p} is adjacent to {cr}",
                                wake=True,
                            )
                        )
        self._prev_adjacent_pairs = cur_adj

        marked_tiles: set[tuple[int, int]] = set()
        for m in self.marks:
            marked_tiles.update(m.tiles)
        cur_marked: set[str] = set()
        for p in sorted(room.players):
            p_pos = find_object(room.grid, p)
            if not p_pos:
                continue
            rc = p_pos[0]
            toks = parse_cell(room.grid[rc[0]][rc[1]])
            if rc in marked_tiles or "DangerMark" in toks:
                cur_marked.add(p)
                if p not in self._prev_marked_players:
                    self.notices.append(
                        InboxNotice(
                            at=round(now, 2),
                            kind="entered_mark",
                            actor=p,
                            tile=[rc[0], rc[1]],
                            detail=f"{p} entered a marked tile at [{rc[0]}, {rc[1]}]",
                            wake=True,
                        )
                    )
        self._prev_marked_players = cur_marked

    def tick(self, room: "RoomState", now: float, *, emit_outcomes: bool = True) -> list["TimelineEvent"]:
        """Advance primitives state by one clock step at now."""
        from core.engine.timeline import TimelineEvent

        played: list[TimelineEvent] = []
        board_changed = False

        # 1. Clear expired marks
        for m in list(self.marks):
            if m.clear_at is not None and m.clear_at <= now + 1e-9:
                for r, c in m.tiles:
                    if 0 <= r < len(room.grid) and 0 <= c < len(room.grid[r]):
                        toks = parse_cell(room.grid[r][c])
                        if m.marker in toks:
                            toks.remove(m.marker)
                            room.grid[r][c] = format_cell(toks)
                            board_changed = True
                self.marks.remove(m)

        # 2. Expire holds
        for actor, ap in list(self.active.items()):
            if (ap.base == "hold" or ap.kind == "hold") and ap.end_at is not None and ap.end_at <= now + 1e-9:
                self.active.pop(actor, None)
                if emit_outcomes:
                    self._emit_outcome(
                        now, actor, ap.kind, "expired",
                        command_id=ap.command_id,
                    )

        # 3. Start due pending primitive events
        due = [ev for ev in self.pending_events if ev.at <= now + 1e-9]
        if due:
            due.sort(key=lambda e: e.at)
            self.pending_events = [ev for ev in self.pending_events if ev.at > now + 1e-9]
            departed: set[str] = set()
            for ev in due:
                if ev.actor in departed:
                    continue
                te = self._start_primitive_event(room.objects, room.grid, ev, now, emit_outcomes=emit_outcomes)
                if te is not None:
                    played.append(te)
                board_changed = True
                if ev.primitive_kind == "change_room":
                    departed.add(ev.actor)
                    actor = ev.actor
                    self.active.pop(actor, None)
                    self.pending_events = [e for e in self.pending_events if e.actor != actor]
                    if emit_outcomes:
                        for c in room.command_queue:
                            if c.actor == actor and c.is_open:
                                c.done = True
                                c.done_at = now
                        self.outcomes = [
                            o for o in self.outcomes
                            if not (o.actor == actor and not o.delivered)
                        ]
                        self.notices = [
                            n for n in self.notices
                            if not (n.actor == actor and not n.delivered and n.kind != "actor_left_room")
                        ]

        # 4. Execute due movement steps
        for actor, ap in list(self.active.items()):
            if ap.base not in STEP_BASES:
                continue
            if ap.next_step_at is None or ap.next_step_at > now + 1e-9:
                continue
            if ap.waiting or ap.pending_step is None:
                self._plan_next(room.objects, room.grid, actor, ap, now, emit_outcomes=emit_outcomes)
                continue
            src, dst, _diag = ap.pending_step
            here = find_object(room.grid, actor)
            if not here or here[0] != src:
                self._plan_next(room.objects, room.grid, actor, ap, now, emit_outcomes=emit_outcomes)
                continue
            if not is_passable(room.objects, room.grid, dst, actor):
                blockers = rigid_occupants(room.objects, room.grid, dst, actor)
                if emit_outcomes:
                    self._emit_outcome(
                        now, actor, ap.kind, "blocked",
                        tile=dst,
                        by=blockers,
                        target=ap.spec.get("target") or ap.spec.get("from"),
                        command_id=ap.command_id,
                        detail=f"blocked by {', '.join(blockers)} at [{dst[0]}, {dst[1]}]",
                    )
                self._plan_next(room.objects, room.grid, actor, ap, now, emit_outcomes=emit_outcomes)
                continue

            move_actor_on_grid(room.objects, room.grid, actor, src, dst)
            board_changed = True
            step_anim = {
                "actor": actor,
                "from": [src[0], src[1]],
                "to": [dst[0], dst[1]],
                "animation": ap.animation or "walk",
                "duration_s": round(ap.step_duration or actor_speed(room.objects, actor), 2),
            }
            played.append(
                TimelineEvent(
                    id=f"step_{uuid.uuid4().hex[:8]}",
                    at=now,
                    kind="intent",
                    actor=actor,
                    perceivers=["all"],
                    narration="",
                    source_command_ids=[ap.command_id] if ap.command_id else [],
                    source_call_type="primitives",  # type: ignore[arg-type]
                    step_animations=[step_anim],
                )
            )
            self._plan_next(room.objects, room.grid, actor, ap, now, emit_outcomes=emit_outcomes)

        if board_changed and not played:
            played.append(
                TimelineEvent(
                    id=f"sync_{uuid.uuid4().hex[:8]}",
                    at=now,
                    kind="consequence",
                    actor="World",
                    perceivers=["all"],
                    narration="",
                    source_call_type="primitives",  # type: ignore[arg-type]
                )
            )

        if emit_outcomes:
            self._check_key_notices(room, now)

        return played

    def project_at(
        self,
        room: "RoomState",
        now: float,
        cutoff: float,
        tick_step_s: float = 0.1,
    ) -> tuple[dict[str, Any], list[list[str]], dict[str, str], list[PrimitiveEvent]]:
        """Simulate deterministically from now to cutoff to get the projected world."""
        from core.engine.timeline import RoomState

        sim_room = RoomState(
            room_id=room.room_id,
            objects=copy.deepcopy(room.objects),
            grid=copy.deepcopy(room.grid),
            behaviors=room.behaviors,
            players=set(room.players),
        )
        sim_prim = RoomPrimitivesState(seed=17, movement_library=self.movement_library)
        sim_prim.active = copy.deepcopy(self.active)
        sim_prim.marks = copy.deepcopy(self.marks)
        sim_prim.pending_events = copy.deepcopy(self.pending_events)
        sim_prim.rng.setstate(self.rng.getstate())

        t = now
        steps = 0
        while t + tick_step_s <= cutoff + 1e-9 and steps < 500:
            t = round(t + tick_step_s, 4)
            sim_prim.tick(sim_room, t, emit_outcomes=False)
            steps += 1

        summaries = {actor: ap.summary() for actor, ap in sorted(sim_prim.active.items())}
        future_outbox = [ev for ev in sim_prim.pending_events if ev.at >= cutoff - 1e-9]
        return sim_room.objects, sim_room.grid, summaries, future_outbox

    def execute_instant_step(
        self,
        room: "RoomState",
        actor: str,
        direction: Any,
        now: float,
    ) -> dict[str, Any]:
        """Run an immediate one-tile player step with no model call."""
        from core.engine.timeline import TimelineEvent

        delta = normalize_step_direction(direction)
        if delta is None:
            return {"ok": False, "blocked": True, "reason": "invalid_direction", "cooldown_ms": 0}
        dr, dc = delta

        # Cancel running movement, pending future events, and open commands for this actor.
        self.active.pop(actor, None)
        self.pending_events = [e for e in self.pending_events if e.actor != actor]
        for c in room.command_queue:
            if c.actor == actor and c.is_open:
                c.done = True
                c.done_at = now

        busy_until = float(self.actor_busy_until.get(actor, 0.0) or 0.0)
        if now < busy_until - 1e-6:
            wait_s = max(0.0, busy_until - now)
            return {
                "ok": False,
                "blocked": False,
                "reason": "cooldown",
                "cooldown_ms": int(round(wait_s * 1000)),
            }

        here = find_object(room.grid, actor)
        if not here:
            return {"ok": False, "blocked": True, "reason": "actor_not_on_board", "cooldown_ms": 0}
        r, c = here[0]
        nr, nc = r + dr, c + dc
        rows = len(room.grid)
        cols = len(room.grid[0]) if rows else 0
        if not (0 <= nr < rows and 0 <= nc < cols):
            return {
                "ok": False,
                "blocked": True,
                "reason": "out_of_bounds",
                "message": "Blocked at the edge of the room.",
                "cooldown_ms": 0,
            }
        if not is_passable(room.objects, room.grid, (nr, nc), actor):
            blockers = rigid_occupants(room.objects, room.grid, (nr, nc), actor)
            who = ", ".join(blockers) if blockers else "an obstacle"
            return {
                "ok": False,
                "blocked": True,
                "reason": "blocked",
                "by": blockers,
                "message": f"Blocked by {who}.",
                "cooldown_ms": 0,
            }

        diag = (dr != 0 and dc != 0)
        dur = round(actor_speed(room.objects, actor) * (2.0 if diag else 1.0), 2)
        move_actor_on_grid(room.objects, room.grid, actor, (r, c), (nr, nc))
        self.actor_busy_until[actor] = round(now + dur, 2)

        step_anim = {
            "actor": actor,
            "from": [r, c],
            "to": [nr, nc],
            "animation": "walk",
            "duration_s": dur,
        }
        ev = TimelineEvent(
            id=f"istep_{uuid.uuid4().hex[:8]}",
            at=now,
            kind="intent",
            actor=actor,
            perceivers=["all"],
            narration=f"Stepped to [{nr}, {nc}].",
            source_call_type="primitives",  # type: ignore[arg-type]
            step_animations=[step_anim],
        )
        room.played_history.append((now, ev))
        if len(room.played_history) > 80:
            room.played_history = room.played_history[-80:]

        self._check_key_notices(room, now)
        return {
            "ok": True,
            "blocked": False,
            "from": [r, c],
            "to": [nr, nc],
            "duration_s": dur,
            "cooldown_ms": int(round(dur * 1000)),
            "animation": step_anim,
            "woke": self.has_wake_items(),
        }
