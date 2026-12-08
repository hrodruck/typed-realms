"""Per-visit layout keys: the level key "EachVisit" (see GameSession.load_level and the orchestrator).

EachVisit = {
  "Reset": true,                    # a return visit loads the level fresh instead of restoring the saved room
  "RandomStart": {                  # on every load, move these objects to random free tiles
    "Floor": "Moss",                # a tile is free when its cell is exactly this object
    "Opposed": ["PlayerBody", "Stag"],  # the second sits in the player's row or column, as far away as it gets
    "Scatter": ["Stone", "Oak"],    # each goes to any other free tile
  },
}
"""

from __future__ import annotations

import random
from typing import Any, Mapping, Optional


def resets_on_visit(level: Optional[Mapping[str, Any]]) -> bool:
    spec = (level or {}).get("EachVisit")
    return bool(isinstance(spec, Mapping) and spec.get("Reset"))


def random_start(grid: list[list[str]], spec: Mapping[str, Any], rng: Optional[random.Random] = None) -> list[list[str]]:
    """Return a copy of grid with the spec's objects moved to random free tiles; the grid is unchanged if it can't be done."""
    rng = rng or random.Random()
    floor = str(spec.get("Floor", ""))
    names = [str(n) for n in (spec.get("Opposed") or [])[:2]] + [str(n) for n in (spec.get("Scatter") or [])]
    if not floor or not names:
        return grid
    out = [[str(cell) for cell in row] for row in grid]
    for row in out:
        for c, cell in enumerate(row):
            parts = [p.strip() for p in cell.split(";") if p.strip() and p.strip() not in names]
            row[c] = ";".join(parts)
    free = {(r, c) for r, row in enumerate(out) for c, cell in enumerate(row) if cell == floor}
    if len(free) < len(names):
        return grid
    opposed = [str(n) for n in (spec.get("Opposed") or [])[:2]]
    taken: dict[str, tuple[int, int]] = {}
    if len(opposed) == 2:
        for _ in range(100):
            p = rng.choice(sorted(free))
            line = [q for q in free if q != p and (q[0] == p[0] or q[1] == p[1])]
            far = max((abs(q[0] - p[0]) + abs(q[1] - p[1]) for q in line), default=0)
            if far >= 4:
                taken[opposed[0]] = p
                taken[opposed[1]] = rng.choice(sorted(q for q in line if abs(q[0] - p[0]) + abs(q[1] - p[1]) == far))
                break
        else:
            return grid
    rest = free - set(taken.values())
    for name in names:
        if name not in taken:
            taken[name] = rng.choice(sorted(rest))
            rest.discard(taken[name])
    for name, (r, c) in taken.items():
        out[r][c] = f"{out[r][c]};{name}"
    return out
