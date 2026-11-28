"""
LevelRepository - Loads and manages v2-only levels for the Python core.

Only supports levels with "Objects" + "Grid" + "Behaviors" (the modern format).
All v1 / precomputed / legacy formats are intentionally ignored.
"""

import json
from pathlib import Path
from typing import Dict, Any, Optional


ARCHIVE_DIRNAME = "archive"


class LevelRepository:
    """Repository for v2 level data.

    Only the top-level *.json files of levels_dir are published. Subfolders such as
    levels/archive/ (retired levels kept for reference) are never loaded, so they stay
    out of the catalog, the play picker and the level links.
    """

    def __init__(self, levels_dir: str = "levels"):
        self.levels_dir = Path(levels_dir)
        self.levels: Dict[str, Dict[str, Any]] = {}
        self._load_all_levels()

    def _load_all_levels(self) -> None:
        """Load all valid v2 levels from the levels directory."""
        if not self.levels_dir.exists():
            raise FileNotFoundError(f"Levels directory not found: {self.levels_dir}")

        self.levels.clear()

        # Non-recursive on purpose: subfolders (ARCHIVE_DIRNAME and any other) are ignored.
        for file_path in self.levels_dir.glob("*.json"):
            if not file_path.is_file():
                continue
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)

                if self._is_valid_v2_level(data):
                    level_name = file_path.stem
                    self.levels[level_name] = {
                        "raw": data,
                        "name": level_name,
                        "file_path": str(file_path),
                    }
            except Exception as e:
                print(f"Warning: Failed to load level {file_path.name}: {e}")

        print(f"LevelRepository: Loaded {len(self.levels)} v2 levels from {self.levels_dir}")

    def _is_valid_v2_level(self, data: Dict[str, Any]) -> bool:
        """Check if this is a valid v2 level (Objects + Grid + Behaviors)."""
        return (
            isinstance(data, dict)
            and "Objects" in data
            and "Grid" in data
            and "Behaviors" in data
            and "InitialMessage" in data
        )

    def get_level(self, level_name: str) -> Optional[Dict[str, Any]]:
        """Get raw level data for a given level name.

        Accepts either bare stem (preferred) or a filename with .json.
        Normalizes internally so callers and LLM output are both robust.
        """
        if not level_name:
            return None
        name = level_name.replace(".json", "").replace(".JSON", "").strip()
        entry = self.levels.get(name)
        return entry["raw"] if entry else None

    def list_levels(self) -> list[str]:
        """Return list of available level names."""
        return list(self.levels.keys())

    def list_catalog(self) -> list[dict[str, Any]]:
        """Return disk levels with entrypoint flag for the play picker."""
        catalog: list[dict[str, Any]] = []
        for name in sorted(self.levels.keys()):
            raw = self.levels[name]["raw"]
            catalog.append({
                "name": name,
                "entrypoint": bool(raw.get("Entrypoint", False)),
                "source": "disk",
            })
        return catalog

    def reload(self) -> None:
        """Reload all levels from disk (useful during development)."""
        self._load_all_levels()

    def get_level_data_for_prompt(self, level_name: str) -> Optional[Dict[str, Any]]:
        """
        Return level data shaped for PromptBuilder (v2 format).
        """
        raw = self.get_level(level_name)
        if not raw:
            return None

        return {
            "objects": raw.get("Objects", {}),
            "grid": raw.get("Grid", []),
            "behaviors": raw.get("Behaviors", {}),
            "initial_message": raw.get("InitialMessage", ""),
            # player_feedback removed in Phase 3
            "carried_message_to_new_level": "",
        }
