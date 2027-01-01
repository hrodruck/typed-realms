"""Shared pytest fixtures for Phase 2 core engine tests."""

from __future__ import annotations

import pytest

from pathlib import Path

from core.levels import LevelRepository
from core.engine import GameSession, TurnOrchestrator

collect_ignore_glob = ["archive/*"]  # tests of archived realms are kept but not run


@pytest.fixture(autouse=True)
def _disable_live_sprite_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sprite tests must not call Jev unless they inject a judge."""
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("FAL_API_KEY", raising=False)
    # Never let a test app start re-key the developer's real sprite cache.
    monkeypatch.setenv("SPRITE_REKEY_ON_STARTUP", "0")


@pytest.fixture(autouse=True)
def _level_call_log_to_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """The level-editing call log (core/logging/call_log.py) writes to a temp file in tests."""
    monkeypatch.setenv("LEVEL_CALL_LOG_FILE", str(tmp_path / "level_assistant_calls.jsonl"))


@pytest.fixture(autouse=True)
def _persistent_world_db_to_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """Keep shared-world SQLite files out of the developer's data directory."""
    from core.api.language import reset_translation_inflight
    from core.api.persistent_runtime import reset_runtime
    from core.persistence.world_store import get_world_store, reset_world_store

    db_path = tmp_path / "persistent_worlds.db"
    monkeypatch.setenv("PERSISTENT_WORLD_DB_PATH", str(db_path))
    monkeypatch.setenv("TRANSLATION_MOCK", "1")
    reset_world_store()
    reset_runtime()
    reset_translation_inflight()
    get_world_store(db_path)
    yield
    reset_runtime()
    reset_translation_inflight()
    reset_world_store()


@pytest.fixture(scope="session")
def level_repo() -> LevelRepository:
    """Real v2 level repository (shared across tests for speed)."""
    return LevelRepository("levels")


@pytest.fixture(scope="session")
def archive_repo() -> LevelRepository:
    """Retired levels in levels/archive/, not published but still checked."""
    return LevelRepository("levels/archive")


@pytest.fixture
def session(level_repo: LevelRepository) -> GameSession:
    """Fresh GameSession for each test."""
    return GameSession(level_repo)


@pytest.fixture
def orchestrator(session: GameSession) -> TurnOrchestrator:
    """TurnOrchestrator with no real LLM (uses built-in mocks via use_mock=True)."""
    return TurnOrchestrator(session)


@pytest.fixture
def valid_markov_state() -> dict:
    """Minimal valid 4-key state dict for restore_markov_state tests."""
    return {
        "objects": {
            "PlayerBody": {
                "z_index": 500,
                "in_grid": True,
                "state": "Healthy warrior (20 health)",
                "sprite_description": "armored adventurer",
            }
        },
        "grid": [["Floor"] * 10 for _ in range(10)],
        "behaviors": {"TestRule": "Do something"},
        "states": {"PlayerBody": "Healthy warrior (20 health)"},
    }


@pytest.fixture
def invalid_markov_state_missing_key() -> dict:
    """State missing one required key (for strict contract tests)."""
    return {
        "objects": {},
        "grid": [],
        "behaviors": {},
        # deliberately missing "states"
    }


@pytest.fixture
def sample_repro_snapshot(valid_markov_state: dict) -> dict:
    """Minimal Turn Repro Snapshot shape (post-snapshot-hygiene format)."""
    return {
        "version": 1,
        "turn": 3,
        "timestamp": 1712345678.0,
        "level_name": "01_treasure_dungeon",
        "command": "look around",
        "state": valid_markov_state,
        "grid": valid_markov_state["grid"],
        "simulator_prompt": "fake prompt for turn 3",
        "simulator_response": "<response>\n### Player View\nYou look around.\n...\n</response>",
        "player_state": "Healthy warrior (20 health)",
        "metadata": {"captured_by": "test"},
    }

@pytest.fixture(autouse=True)
def _tests_read_archived_levels(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests may still load retired levels, which moved to levels/archive/.

    Only lookups by name fall back to the archive; listing and the catalog stay
    published-only, so archived levels remain absent from the picker.
    """
    orig_get = LevelRepository.get_level

    def get_level(self, level_name):
        found = orig_get(self, level_name)
        if found is not None or not level_name:
            return found
        archive = self.levels_dir / "archive"
        if self.levels_dir.name == "archive" or not archive.is_dir():
            return None
        import json
        name = str(level_name).replace(".json", "").replace(".JSON", "").strip()
        path = archive / f"{name}.json"
        if not path.is_file():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if self._is_valid_v2_level(data) else None

    monkeypatch.setattr(LevelRepository, "get_level", get_level)

    orig_read = Path.read_text

    def read_text(self, *args, **kwargs):
        if not self.exists() and self.suffix == ".json" and self.parent.name == "levels":
            alt = self.parent / "archive" / self.name
            if alt.is_file():
                return orig_read(alt, *args, **kwargs)
        return orig_read(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_text)


@pytest.fixture(autouse=True)
def _pin_old_default_starting_level(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests written before the restructure start on the old default, 01_treasure_dungeon.

    That level is archived now, but tests can still load archived levels by name.
    """
    from core import main as main_module

    monkeypatch.setattr(main_module, "DEFAULT_STARTING_LEVEL", "01_treasure_dungeon")
    orig_start = GameSession.start_run

    def start_run(self, starting_level=None):
        return orig_start(self, starting_level=starting_level or "01_treasure_dungeon")

    monkeypatch.setattr(GameSession, "start_run", start_run)
