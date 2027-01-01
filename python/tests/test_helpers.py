"""Test helpers for loading real level data."""

import json
from pathlib import Path
from typing import Any


def _find_levels_root() -> Path:
    """
    Robustly locate the shared levels/ directory (at migration worktree root)
    by walking upward from this file. Works regardless of cwd or worktree layout.
    """
    start = Path(__file__).resolve()
    for parent in [start] + list(start.parents):
        candidate = parent / "levels"
        if candidate.is_dir() and (candidate / "00_prompt_warrior.json").exists():
            return candidate
        # Also support running from inside the python/ subtree
        if (parent / "migration" / "levels").is_dir():
            return parent / "migration" / "levels"
    # Fallback: assume standard layout relative to repo root
    return Path(__file__).resolve().parents[3] / "levels"


LEVELS_ROOT = _find_levels_root()


def load_v2_level(name: str) -> dict[str, Any]:
    """
    Load a v2 level JSON and return it in the shape expected by PromptBuilder.
    """
    level_path = LEVELS_ROOT / f"{name}.json"
    if not level_path.exists():
        level_path = LEVELS_ROOT / "archive" / f"{name}.json"

    if not level_path.exists():
        raise FileNotFoundError(f"Level not found: {level_path}")

    with open(level_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    # Convert to the runtime shape used by prompts
    level_data: dict[str, Any] = {
        "objects": data.get("Objects", {}),
        "grid": data.get("Grid", []),
        "behaviors": data.get("Behaviors", {}),
        # player_feedback removed in Phase 3
        "carried_message_to_new_level": "",
    }

    # Also keep raw data for other uses
    level_data["raw"] = data
    return level_data
