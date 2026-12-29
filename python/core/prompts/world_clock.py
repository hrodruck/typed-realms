"""Shared persistent-world clock. Reports time only; the model decides what changes."""

import math
import os
import time
from typing import Any, Dict, Optional, Tuple

WARNING_TICKS = 10
NEW_DAY_SOON = "A new day dawns soon."
NEW_DAY_BEGAN = "A new day began."


def world_tick(created_at: float, at: float) -> int:
    raw = os.getenv("WORLD_TICK_SECONDS", "").strip()
    seconds = float(raw) if raw else 20.0
    return math.floor((at - created_at) / seconds)


def reset_boundary(tick: int, reset_ticks: Optional[int]) -> int:
    """Latest reset boundary (a positive multiple of reset_ticks) at or before tick; 0 if none."""
    if not reset_ticks or reset_ticks <= 0 or tick < reset_ticks:
        return 0
    return (tick // reset_ticks) * reset_ticks


def clock_lines(clock: Optional[Dict[str, Any]], arrival: bool = False,
                now: Optional[float] = None) -> Tuple[str, str]:
    if clock is None:
        return "", ""
    now = time.time() if now is None else now
    created = float(clock["created_at"])
    b = world_tick(created, now)
    tick = f"World tick: {b}."
    reset_ticks = clock.get("reset_ticks")
    if reset_ticks:
        extra = []
        if clock.get("new_day_pending"):
            extra.append(NEW_DAY_BEGAN)
        to_next = int(reset_ticks) - (b % int(reset_ticks))
        if to_next <= WARNING_TICKS:
            extra.append(NEW_DAY_SOON)
        if extra:
            tick += "\n" + "\n".join(extra)
    gap = ""
    empty = clock.get("empty_since")
    if arrival and empty is not None and now > float(empty):
        a = world_tick(created, float(empty))
        boundary = int(clock.get("reset_boundary") or 0)
        if boundary and a < boundary <= b:
            # Time before the last reset no longer matters: the room was restored then.
            a = boundary
            empty = created + boundary * tick_seconds()
        if a != b and now > float(empty):
            minutes = max(1, round((now - float(empty)) / 60))
            gap = (f"This room sat empty from world tick {a} to {b} (about {minutes} minutes). "
                   "Before anything else, bring the room up to date for that time.")
    return tick, gap


def tick_seconds() -> float:
    raw = os.getenv("WORLD_TICK_SECONDS", "").strip()
    return float(raw) if raw else 20.0
