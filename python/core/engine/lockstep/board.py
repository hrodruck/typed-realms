"""Board substrate: grid, positions, walkability, timing, A* pathfinding, and attachments.

Code is the sole writer of positions. Zero game-specific object names live here.
"""

from __future__ import annotations

import copy
import heapq
import re
from typing import Any, Iterable, Optional

CONTROLLED_RE = re.compile(r"ControlledBy\s*:\s*([^;,()\n]+)", re.IGNORECASE)

DIRS_8: tuple[tuple[int, int], ...] = (
    (-1, 0), (1, 0), (0, -1), (0, 1),
    (-1, -1), (-1, 1), (1, -1), (1, 1),
)

DIR_NAME_TO_DELTA: dict[str, tuple[int, int]] = {
    "n": (-1, 0), "north": (-1, 0), "up": (-1, 0),
    "s": (1, 0), "south": (1, 0), "down": (1, 0),
    "w": (0, -1), "west": (0, -1), "left": (0, -1),
    "e": (0, 1), "east": (0, 1), "right": (0, 1),
    "nw": (-1, -1), "ne": (-1, 1), "sw": (1, -1), "se": (1, 1),
}


def parse_direction(direction: Any) -> Optional[tuple[int, int]]:
    """Parse [dr, dc] or cardinal/diagonal name into a one-tile (dr, dc) delta."""
    if isinstance(direction, str):
        return DIR_NAME_TO_DELTA.get(direction.strip().lower())
    if isinstance(direction, (list, tuple)) and len(direction) == 2:
        try:
            dr = int(direction[0])
            dc = int(direction[1])
        except (TypeError, ValueError):
            return None
        if abs(dr) <= 1 and abs(dc) <= 1 and (dr != 0 or dc != 0):
            return (dr, dc)
    return None


def controlled_by_name(obj: Any) -> str:
    """Return the player name from ControlledBy in an object's state or field."""
    if not isinstance(obj, dict):
        return ""
    explicit = obj.get("ControlledBy")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    m = CONTROLLED_RE.search(str(obj.get("state", "") or ""))
    return m.group(1).strip().rstrip(".") if m else ""


def player_body_keys(objects: dict[str, Any]) -> list[str]:
    """Identify player bodies strictly via ControlledBy (never a hard-coded name)."""
    out: list[str] = []
    for key, obj in objects.items():
        if isinstance(obj, dict) and obj.get("in_grid") is not False and controlled_by_name(obj):
            out.append(key)
    return out


def chebyshev(a: tuple[int, int], b: tuple[int, int]) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]))


class Board:
    """Mutable grid + objects substrate with deterministic deep cloning for projection."""

    def __init__(
        self,
        grid: list[list[str]],
        objects: dict[str, dict[str, Any]],
        facing: Optional[dict[str, tuple[int, int]]] = None,
    ) -> None:
        self.grid: list[list[str]] = [list(row) for row in grid]
        self.objects: dict[str, dict[str, Any]] = copy.deepcopy(objects)
        self.facing: dict[str, tuple[int, int]] = dict(facing or {})

    def clone(self) -> "Board":
        return Board(self.grid, self.objects, self.facing)

    @property
    def rows(self) -> int:
        return len(self.grid)

    @property
    def cols(self) -> int:
        return len(self.grid[0]) if self.grid else 0

    def in_bounds(self, r: int, c: int) -> bool:
        return 0 <= r < self.rows and 0 <= c < self.cols

    def cell_tokens(self, r: int, c: int) -> list[str]:
        if not self.in_bounds(r, c):
            return []
        raw = str(self.grid[r][c] or "")
        return [tok for tok in raw.split(";") if tok]

    def set_cell_tokens(self, r: int, c: int, tokens: list[str]) -> None:
        if not self.in_bounds(r, c):
            return
        deduped: list[str] = []
        for t in tokens:
            if t and t not in deduped:
                deduped.append(t)
        self.grid[r][c] = ";".join(deduped)

    def find_positions(self, key: str) -> list[tuple[int, int]]:
        hits: list[tuple[int, int]] = []
        for r, row in enumerate(self.grid):
            for c, cell in enumerate(row):
                if key in str(cell or "").split(";"):
                    hits.append((r, c))
        return hits

    def find_actor(self, key: str) -> Optional[tuple[int, int]]:
        hits = self.find_positions(key)
        return hits[0] if hits else None

    def is_rigid(self, key: str, mark_object_keys: set[str]) -> bool:
        if key in mark_object_keys:
            return False
        obj = self.objects.get(key)
        if not isinstance(obj, dict):
            return False
        return bool(obj.get("RigidBody"))

    def is_walkable(
        self,
        r: int,
        c: int,
        actor: str,
        mark_object_keys: set[str],
        ignored_keys: Optional[set[str]] = None,
    ) -> bool:
        if not self.in_bounds(r, c):
            return False
        ignore = set(ignored_keys or ())
        ignore.add(actor)
        for tok in self.cell_tokens(r, c):
            if tok in ignore or tok in mark_object_keys:
                continue
            if self.is_rigid(tok, mark_object_keys):
                return False
        return True

    def step_duration(self, actor: str, dr: int, dc: int, speed_mult: float = 1.0) -> float:
        """Return world seconds for one step: Speed * (2 if diagonal else 1) / speed_mult."""
        obj = self.objects.get(actor) if isinstance(self.objects.get(actor), dict) else {}
        base_speed = float(obj.get("Speed", 1.0) or 1.0)
        if base_speed <= 0:
            base_speed = 1.0
        mult = float(speed_mult) if speed_mult and speed_mult > 0 else 1.0
        diag = 2.0 if (dr != 0 and dc != 0) else 1.0
        return round((base_speed * diag) / mult, 4)

    def place(self, key: str, r: int, c: int) -> bool:
        if not self.in_bounds(r, c):
            return False
        tokens = self.cell_tokens(r, c)
        if key not in tokens:
            tokens.append(key)
            self.set_cell_tokens(r, c, tokens)
        return True

    def remove(self, key: str, r: Optional[int] = None, c: Optional[int] = None) -> bool:
        removed = False
        if r is not None and c is not None:
            if not self.in_bounds(r, c):
                return False
            tokens = self.cell_tokens(r, c)
            if key in tokens:
                self.set_cell_tokens(r, c, [t for t in tokens if t != key])
                removed = True
            return removed
        for rr in range(self.rows):
            for cc in range(self.cols):
                tokens = self.cell_tokens(rr, cc)
                if key in tokens:
                    self.set_cell_tokens(rr, cc, [t for t in tokens if t != key])
                    removed = True
        return removed

    def move_actor(
        self,
        actor: str,
        dst: tuple[int, int],
        attachments: Optional[dict[str, set[str]]] = None,
    ) -> Optional[tuple[tuple[int, int], tuple[int, int]]]:
        """Atomically move actor (and any attached objects) from current tile to dst."""
        src = self.find_actor(actor)
        if src is None or not self.in_bounds(dst[0], dst[1]):
            return None
        if src == dst:
            return (src, dst)
        dr = max(-1, min(1, dst[0] - src[0]))
        dc = max(-1, min(1, dst[1] - src[1]))
        self.facing[actor] = (dr, dc)
        self.remove(actor, src[0], src[1])
        self.place(actor, dst[0], dst[1])
        for child in sorted((attachments or {}).get(actor, ())):
            self.remove(child)
            self.place(child, dst[0], dst[1])
        return (src, dst)

    def shortest_path(
        self,
        actor: str,
        start: tuple[int, int],
        goals: Iterable[tuple[int, int]],
        mark_object_keys: set[str],
        ignored_keys: Optional[set[str]] = None,
    ) -> list[tuple[int, int]]:
        """A* path from start to the closest reachable tile in goals (diagonal cost 2, ortho cost 1).

        Returns the list of tiles AFTER start, or [] if start is already in goals or unreachable.
        """
        goal_set = {g for g in goals if self.in_bounds(g[0], g[1])}
        if not goal_set or start in goal_set:
            return []

        def heuristic(p: tuple[int, int]) -> int:
            return min(abs(p[0] - g[0]) + abs(p[1] - g[1]) for g in goal_set)

        open_heap: list[tuple[int, int, tuple[int, int]]] = [(heuristic(start), 0, start)]
        g_score: dict[tuple[int, int], int] = {start: 0}
        came_from: dict[tuple[int, int], tuple[int, int]] = {}

        while open_heap:
            _, cost, cur = heapq.heappop(open_heap)
            if cur in goal_set:
                path: list[tuple[int, int]] = []
                node = cur
                while node != start:
                    path.append(node)
                    node = came_from[node]
                path.reverse()
                return path
            if cost > g_score.get(cur, 10**9):
                continue
            for dr, dc in DIRS_8:
                nr, nc = cur[0] + dr, cur[1] + dc
                nxt = (nr, nc)
                if not self.is_walkable(nr, nc, actor, mark_object_keys, ignored_keys):
                    continue
                step_cost = 2 if (dr != 0 and dc != 0) else 1
                cand = cost + step_cost
                if cand < g_score.get(nxt, 10**9):
                    g_score[nxt] = cand
                    came_from[nxt] = cur
                    heapq.heappush(open_heap, (cand + heuristic(nxt), cand, nxt))
        return []
