"""Shared persistent-world clock. Reports time only; the model decides what changes."""

import math
import os
import time
from typing import Any, Dict, Optional, Tuple


def world_tick(created_at: float, at: float) -> int:
    raw = os.getenv("WORLD_TICK_SECONDS", "").strip()
    seconds = float(raw) if raw else 20.0
    return math.floor((at - created_at) / seconds)


def clock_lines(clock: Optional[Dict[str, Any]], arrival: bool = False,
                now: Optional[float] = None) -> Tuple[str, str]:
    if clock is None:
        return "", ""
    now = time.time() if now is None else now
    created = float(clock["created_at"])
    b = world_tick(created, now)
    tick = f"World tick: {b}."
    gap = ""
    empty = clock.get("empty_since")
    if arrival and empty is not None and now > float(empty):
        a = world_tick(created, float(empty))
        if a != b:
            minutes = max(1, round((now - float(empty)) / 60))
            gap = (f"This room sat empty from world tick {a} to {b} (about {minutes} minutes). "
                   "Before anything else, bring the room up to date for that time.")
    return tick, gap
