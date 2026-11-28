""""Play from start" for headless runs: the same path the editor button takes.

Registers a level library into the session (as POST /sessions/{id}/levels/sync does) and picks
the dungeon's Entrypoint level for the edited level (as POST /levels/play-from-start does).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.api.level_sync import register_library_levels
from core.engine import GameSession
from core.levels import LevelRepository
from core.levels.dungeon import PlayFromStart, merge_levels, resolve_play_from_start


@dataclass
class PlayFromStartPlan:
    entrypoint: str
    resolution: PlayFromStart
    registered: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)


def load_library_file(path: Path) -> dict[str, Any]:
    """Read a level library export: {level_name: level}, e.g. user://level_library.json.

    A single level file (with Grid/Objects/Behaviors) is accepted too, keyed by its level_name
    or file stem.
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object")
    if "Grid" in data and "Behaviors" in data:
        name = str(data.get("level_name") or Path(path).stem)
        return {name: data}
    return {str(k): v for k, v in data.items() if isinstance(v, dict)}


def plan_play_from_start(
    session: GameSession,
    repo: LevelRepository,
    level_name: str,
    library: dict[str, Any] | None = None,
    last_entrypoint: str | None = None,
    entrypoint_override: str | None = None,
) -> PlayFromStartPlan:
    """Sync `library` into `session` and choose where the run starts.

    `entrypoint_override` plays the role of the editor's dropdown. Raises ValueError when no
    start can be chosen.
    """
    registered, failed = register_library_levels(session, library or {})
    published = {name: repo.get_level(name) or {} for name in repo.list_levels()}
    levels = merge_levels(published, session.get_registered_levels())
    resolution = resolve_play_from_start(level_name, levels, last_entrypoint)
    entrypoint = (entrypoint_override or "").strip() or resolution.entrypoint
    if not entrypoint:
        raise ValueError(
            f"No Entrypoint level reaches {level_name!r}. Pass --starting-level to choose one "
            f"(entrypoints: {', '.join(resolution.entrypoints) or 'none'})."
        )
    return PlayFromStartPlan(entrypoint, resolution, registered, failed)