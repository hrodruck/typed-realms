"""Clean lockstep real-time engine for Prompt Warrior.

Each concept lives in one place:
- clock.py: world time, scheduled sends (k * P), fixed takeover at s + c, early-wait & late-freeze.
- board.py: single source of truth for positions, grid, walkability, timing, A* paths, arrow steps.
- library.py: declarative realm movement library built on generic engine bases.
- marks.py: realm-defined overlay marks and generic geometry shapes (including actor-anchored marks).
- notices.py: realm-defined geometric notices with false-to-true edge triggering and hysteresis.
- state_view.py: derived Health/Inventory closing lines and clean narration formatting.
- sim.py: room simulation, exact projection to s + c, atomic room changes, world container.
- model_call.py: Cerebras inkling-2-small streaming call + strict JSON plan parser.
- runner.py: async session runner bridging LockstepWorld to FastAPI/WebSockets.
"""

from __future__ import annotations

from typing import Any


def is_lockstep_level(level_data: Any) -> bool:
    """True when a level specifies Mode == 'lockstep'."""
    if not isinstance(level_data, dict):
        return False
    mode = level_data.get("Mode")
    if isinstance(mode, str) and mode.strip().lower() == "lockstep":
        return True
    block = level_data.get("Lockstep")
    if isinstance(block, dict) and block.get("enabled") is True:
        return True
    return False
