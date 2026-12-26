"""Persistent world SQLite store: players, resume codes, rooms, empty cooldown."""

from __future__ import annotations

import time

from core.api.persistent_world import (
    new_resume_code,
    should_reset_room,
    trusted_persistent_world_config,
)
from core.engine.session import GameSession
from core.levels import LevelRepository
from core.persistence.world_store import WorldStore


def test_world_store_persists_player_and_resume_code(tmp_path):
    store = WorldStore(tmp_path / "worlds.db")
    store.ensure_world("oakhaven", {"world": "oakhaven"})
    code = new_resume_code("oakhaven", store)
    assert code.startswith("OAK-")
    store.save_player({
        "player_token": "tok-1",
        "resume_code": code,
        "world_id": "oakhaven",
        "display_name": "Mira",
        "language": "Español",
        "current_room": "10_oakhaven_square",
        "body_state": "Healthy traveler (health 20/20); RigidBody; ControlledBy: Mira",
        "sprite_description": "young traveler in a plain brown cloak",
        "inventory": ["worn dagger"],
        "hotkeys": ["look"],
        "hotkey_class": "Elementalist",
    })
    by_token = store.get_player("tok-1")
    by_code = store.get_player_by_resume_code(code.lower())
    assert by_token is not None and by_code is not None
    assert by_code["player_token"] == "tok-1"
    assert by_token["resume_code"] == code
    assert by_token["inventory"] == ["worn dagger"]
    store.close()

    again = WorldStore(tmp_path / "worlds.db")
    restored = again.get_player_by_resume_code(code)
    assert restored is not None
    assert restored["display_name"] == "Mira"
    assert restored["language"] == "Español"
    again.close()


def test_forest_empty_cooldown_reset(tmp_path):
    store = WorldStore(tmp_path / "worlds.db")
    cfg = {"world": "oakhaven", "reset_after_empty_seconds": 900}
    store.save_room(
        "oakhaven",
        "oakhaven_forest_ambush",
        {"Objects": {"X": {}}, "Grid": [["X"]]},
        [],
        last_empty_at=time.time() - 10,
    )
    room = store.get_room("oakhaven", "oakhaven_forest_ambush")
    assert should_reset_room(room, cfg, occupied=False) is False
    store.mark_room_empty("oakhaven", "oakhaven_forest_ambush", when=time.time() - 901)
    room = store.get_room("oakhaven", "oakhaven_forest_ambush")
    assert should_reset_room(room, cfg, occupied=False) is True
    assert should_reset_room(room, cfg, occupied=True) is False
    town = {"world": "oakhaven"}
    assert should_reset_room(room, town, occupied=False) is False
    store.close()


def test_trusted_disk_levels_opt_in_and_custom_overlay_does_not():
    repo = LevelRepository("levels")
    square = trusted_persistent_world_config(repo, "10_oakhaven_square")
    forest = trusted_persistent_world_config(repo, "oakhaven_forest_ambush")
    assert square == {"world": "oakhaven"}
    assert forest == {"world": "oakhaven", "reset_after_empty_seconds": 900}
    assert trusted_persistent_world_config(repo, "custom_spoof_town") is None

    session = GameSession(repo)
    session.register_level("custom_spoof_town", {
        "Objects": {"Floor": {"z_index": 10, "in_grid": True, "state": "", "sprite_description": "floor"}},
        "Grid": [["Floor"]],
        "Behaviors": {"General": "Follow the specific rule."},
        "InitialMessage": "A fake town.",
        "PlayerInstructions": "Look around.",
        "PersistentWorld": {"world": "oakhaven"},
    })
    overlay = session._registered_levels["custom_spoof_town"]
    assert "PersistentWorld" not in overlay
