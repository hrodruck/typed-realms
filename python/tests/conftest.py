"""Shared pytest fixtures for Phase 2 core engine tests."""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

import pytest

# Normal test runs are offline. Only explicitly requested live evals may use real services.
def _live_evals_requested() -> bool:
    if os.environ.get("RUN_LIVE_EVALS") == "1":
        return True
    for i, arg in enumerate(sys.argv[1:], start=1):
        expr = ""
        if arg == "-m" and i + 1 < len(sys.argv):
            expr = sys.argv[i + 1]
        elif arg.startswith("-m") and arg != "-m" and not arg.startswith("--"):
            expr = arg[2:]
        words = expr.replace("(", " ").replace(")", " ").split()
        if "live" in words and "not" not in words:
            return True
    return False


LIVE_EVALS = _live_evals_requested()

if not LIVE_EVALS:
    import dotenv

    # A developer's local .env must not turn a normal test run into a live one.
    dotenv.load_dotenv = lambda *args, **kwargs: False
    for _key in (
        "ANTHROPIC_API_KEY", "CELERIS_API_KEY", "CEREBRAS_API_KEY", "FAL_API_KEY",
        "GROK_API_KEY", "IMG_API_KEY", "MERCURY_API_KEY", "OPENAI_API_KEY",
        "OPENROUTER_API_KEY", "OPEN_ROUTER_API_KEY", "RUNWARE_API_KEY",
        "TYPESAFE_API_KEY", "XAI_API_KEY", "IMG_API_URL", "IMG_URL",
    ):
        os.environ.pop(_key, None)
    # Placeholder lets the sprite manager start; without IMG_API_URL it makes no request
    # and returns the usual fallback image.
    OFFLINE_IMAGE_KEY = "offline-test-image-key"

    def _is_local(host) -> bool:
        if host is None:
            return True
        if isinstance(host, bytes):
            host = host.decode(errors="ignore")
        host = str(host)
        return host in ("", "localhost", "::1", "::", "0.0.0.0") or host.startswith("127.")

    _connect = socket.socket.connect
    _connect_ex = socket.socket.connect_ex
    _getaddrinfo = socket.getaddrinfo

    def _check_address(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple):
            if not _is_local(address[0]):
                raise OSError("External network is disabled during tests; mock this request.")

    def _offline_connect(self, address):
        _check_address(self, address)
        return _connect(self, address)

    def _offline_connect_ex(self, address):
        _check_address(self, address)
        return _connect_ex(self, address)

    def _offline_getaddrinfo(host, *args, **kwargs):
        if not _is_local(host):
            raise socket.gaierror("External network is disabled during tests; mock this request.")
        return _getaddrinfo(host, *args, **kwargs)

    socket.socket.connect = _offline_connect
    socket.socket.connect_ex = _offline_connect_ex
    socket.getaddrinfo = _offline_getaddrinfo

from core.levels import LevelRepository
from core.engine import GameSession, TurnOrchestrator

collect_ignore_glob = ["archive/*"]  # tests of archived realms are kept but not run


@pytest.fixture(scope="session")
def _fallback_sprite_original():
    from core.sprites import sprite_manager

    return sprite_manager._colorful_question_mark


@pytest.fixture(scope="session")
def _fallback_sprite_cache(_fallback_sprite_original):
    cache = {}

    def cached(size: int = 256):
        if size not in cache:
            cache[size] = _fallback_sprite_original(size)
        # Every caller gets its own image, as it did when each one was rendered.
        return cache[size].copy()

    return cached


@pytest.fixture(autouse=True)
def _reuse_fallback_sprite(request, monkeypatch: pytest.MonkeyPatch, _fallback_sprite_cache) -> None:
    """Offline tests repeatedly draw the same deterministic fallback image."""
    from core.sprites import sprite_manager

    # Keep the dedicated rendering test exercising the uncached implementation.
    if request.node.name != "test_fallback_question_mark_is_colorful_and_transparent":
        monkeypatch.setattr(sprite_manager, "_colorful_question_mark", _fallback_sprite_cache)


@pytest.fixture(autouse=True)
def _disable_live_sprite_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sprite tests must not call Jev unless they inject a judge."""
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    monkeypatch.delenv("FAL_API_KEY", raising=False)
    # Never let a test app start re-key the developer's real sprite cache.
    monkeypatch.setenv("SPRITE_REKEY_ON_STARTUP", "0")
    if not LIVE_EVALS:
        if not any(os.environ.get(k) for k in ("IMG_API_KEY", "RUNWARE_API_KEY")):
            monkeypatch.setenv("IMG_API_KEY", OFFLINE_IMAGE_KEY)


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
