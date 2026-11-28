"""Comprehensive unit tests for GameSession (core state container)."""

import copy

import pytest

from core.engine import GameSession
from core.levels import LevelRepository


@pytest.fixture
def session(level_repo: LevelRepository) -> GameSession:
    """Fresh session per test (from conftest)."""
    return GameSession(level_repo)


def test_registered_level_overlay_loads_before_disk(session: GameSession):
    session.load_level("01_treasure_dungeon")
    custom_name = "custom_test_room"
    custom_grid = copy.deepcopy(session.current_grid)
    custom_objects = copy.deepcopy(session.current_objects)
    custom_objects["PlayerBody"]["state"] = "Custom overlay warrior"
    payload = {
        "level_name": custom_name,
        "Grid": custom_grid,
        "Objects": custom_objects,
        "Behaviors": copy.deepcopy(session.current_behaviors),
        "InitialMessage": "Custom intro",
        "PlayerInstructions": "Custom hints",
    }
    assert session.register_level(custom_name, payload) is True
    assert session.load_level(custom_name) is True
    assert session.current_level_name == custom_name
    assert session.current_objects["PlayerBody"]["state"] == "Custom overlay warrior"
    assert session._level_initial_message == "Custom intro"


def test_load_level_normalization_and_initial_message(session: GameSession):
    # With .json suffix
    ok = session.load_level("01_treasure_dungeon.json")
    assert ok is True
    assert session.current_level_name == "01_treasure_dungeon"
    assert session.current_objects  # populated

    # Initial message caching
    msg = session.get_and_clear_initial_message()
    assert isinstance(msg, str)

    # Calling again should be empty (cleared)
    assert session.get_and_clear_initial_message() == ""


def test_persistence_extract_and_apply(session: GameSession):
    session.load_level("01_treasure_dungeon")

    # Simulate some state change
    session.current_objects["PlayerBody"]["state"] = "Wounded but carrying shovel"
    session.current_states["PlayerBody"] = "Wounded but carrying shovel"
    session.current_objects["GoldenShovel"] = {"state": "shiny", "z_index": 10}

    session.extract_persistent_data(["PlayerBody", "GoldenShovel"])

    assert "PlayerBody" in session.persistent_player_data
    assert "GoldenShovel" in session.persistent_player_data

    # Load a different level and apply
    session.load_level("treasure_dungeon_level_2")
    session.apply_persistent_data()

    assert session.current_objects["PlayerBody"]["state"] == "Wounded but carrying shovel"
    assert "GoldenShovel" in session.current_objects


def test_persistence_extract_and_apply_includes_behaviors(session: GameSession):
    """PersistencyKeys that name behavior rules (e.g. Blessing) must carry the rule text
    so the destination level's simulator knows how to interpret the mechanic.
    """
    session.load_level("01_treasure_dungeon")
    assert "Blessing" in session.current_behaviors, "fountain level must define the Blessing behavior"

    # Mark that player has blessing (via inventory, as per current rule) and request the behavior carried
    session.current_objects["Inventory"]["state"] = '["pebble", "blessing"]'
    session.current_states["Inventory"] = '["pebble", "blessing"]'

    session.extract_persistent_data(["PlayerBody", "Inventory", "Blessing"])

    # Objects / state carried
    assert "PlayerBody" in session.persistent_player_data
    assert "Inventory" in session.persistent_player_data
    # Behavior rule carried separately
    assert "Blessing" in session.persistent_player_behaviors
    assert "If the player has at least one" in session.persistent_player_behaviors["Blessing"]

    # Switch level (goblins does not define Blessing)
    session.load_level("treasure_dungeon_level_2")
    assert "Blessing" not in session.current_behaviors

    session.apply_persistent_data()

    # Rule text must now be present in the active behaviors for the goblin level
    assert "Blessing" in session.current_behaviors
    assert len(session.current_behaviors["Blessing"]) > 20
    # Inventory object + blessing item also arrived
    assert "Inventory" in session.current_objects
    assert "blessing" in session.current_objects["Inventory"].get("state", "")


def test_recompute_backup_restore_and_clear(session: GameSession):
    session.load_level("01_treasure_dungeon")
    original_objects = copy.deepcopy(session.current_objects)

    session.backup_for_recompute("test command")

    # Mutate state
    session.current_objects.clear()
    session.current_objects["PlayerBody"] = {"state": "messed up"}

    # Restore
    restored = session.restore_from_backup()
    assert restored is True
    assert session.current_objects["PlayerBody"]["state"] == original_objects["PlayerBody"]["state"]

    # last_player_input is preserved until cleared
    assert session.last_player_input == "test command"

    session.clear_recompute_backup()
    assert session.last_player_input == ""
    assert session.get_recompute_backup() is None


def test_recompute_backup_rewinds_room_identity_after_transition(session: GameSession):
    """Recompute after a door must restore the leaving room, not keep the destination name."""
    assert session.load_level("00_one_tool") is True
    hall_name = session.current_level_name
    hall_objects = copy.deepcopy(session.current_objects)
    session.backup_for_recompute("go through the iron door")

    assert session.load_level("one_tool_east") is True
    assert session.current_level_name == "one_tool_east"
    assert "Poltergeist" in session.current_objects

    assert session.restore_from_backup() is True
    assert session.current_level_name == hall_name
    assert session.current_objects["PlayerBody"]["state"] == hall_objects["PlayerBody"]["state"]
    assert "IronDoor" in session.current_objects
    assert "Poltergeist" not in session.current_objects


def test_restore_markov_state_strict_contract(session: GameSession, valid_markov_state, invalid_markov_state_missing_key):
    """The single canonical restore path must be strict (4 keys exactly)."""
    # Happy path
    session.restore_markov_state(valid_markov_state)
    assert "PlayerBody" in session.current_objects
    assert len(session.current_grid) == 10

    # Every missing key must raise with clear message
    with pytest.raises(ValueError, match="missing required key"):
        session.restore_markov_state(invalid_markov_state_missing_key)

    # Partial dicts also fail
    with pytest.raises(ValueError):
        session.restore_markov_state({"objects": {}, "grid": []})  # missing behaviors + states


def test_build_prompt_wrappers_use_current_state(session: GameSession):
    session.load_level("01_treasure_dungeon")

    initial = session.build_initial_prompt("You carry a blessing.")
    assert "CARRIED CONTEXT FROM PREVIOUS LEVEL" in initial or "blessing" in initial.lower()

    turn = session.build_turn_prompt("drink from fountain")
    assert "drink from fountain" in turn
    assert "You are a fast, strict roguelike state updater" in turn


def test_start_run_initializes_fountain(session: GameSession):
    prompt = session.start_run()
    assert session.current_level_name == "01_treasure_dungeon"
    assert isinstance(prompt, str) and len(prompt) > 100
    assert session.persistent_player_data == {}
    assert session.persistent_player_behaviors == {}


def test_get_render_data_shape(session: GameSession):
    session.load_level("01_treasure_dungeon")
    data = session.get_render_data()
    assert data["level_name"] == "01_treasure_dungeon"
    assert "objects" in data and "grid" in data and "states" in data


def test_behaviors_snapshot_update_and_reset(session: GameSession):
    session.load_level("01_treasure_dungeon")

    snap = session.get_behaviors_snapshot()
    assert snap["level_name"] == "01_treasure_dungeon"
    assert isinstance(snap["behaviors"], dict)
    assert snap["behaviors"] == snap["initial_behaviors"]

    original = copy.deepcopy(snap["initial_behaviors"])
    modified = copy.deepcopy(original)
    first_key = next(iter(modified))
    modified[first_key] = "Modified rule text for testing."

    session.update_behaviors(modified)
    assert session.current_behaviors[first_key] == "Modified rule text for testing."

    session.reset_behaviors_to_initial()
    assert session.current_behaviors == original
    assert session.current_behaviors is not session._initial_behaviors


def test_start_run_with_explicit_starting_level(session: GameSession):
    """AI runs (ai_player) can now request a non-default starting level."""
    prompt = session.start_run(starting_level="03_chess")
    assert session.current_level_name == "03_chess"
    assert isinstance(prompt, str) and len(prompt) > 50
    # Default path still works
    session2 = GameSession(session.level_repo)
    session2.start_run()
    assert session2.current_level_name == "01_treasure_dungeon"
