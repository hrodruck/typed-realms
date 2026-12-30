"""
Golden tests for PromptBuilder v2.

These tests ensure that the Python port produces prompts that are
**byte-for-byte identical** to the original GDScript implementation.

Current status:
- Structural + critical text contracts are enforced (headers, rules, JSON shape).
- Full byte-identical golden files (captured from legacy_godot/PromptBuilder.gd)
  will be added once a one-time capture run is performed.

To capture real goldens later:
1. Temporarily add debug output in legacy_godot/PromptBuilder.gd
2. Run the original game and capture the exact prompt strings
3. Save them in tests/goldens/ and switch these tests to exact == comparison.
"""

from pathlib import Path
from unittest.mock import patch


from core.prompts import build_turn_prompt_v2
from tests.test_helpers import load_v2_level


GOLDENS_DIR = Path(__file__).parent / "goldens"


def _load_golden(name: str) -> str:
    path = GOLDENS_DIR / name
    return path.read_text(encoding="utf-8").strip()


def test_turn_prompt_v2_deterministic():
    """Turn prompt must be stable (random array is patched for determinism)."""
    level_data = load_v2_level("01_treasure_dungeon")

    # Patch the random call so the prompt is fully deterministic in CI
    with patch("core.prompts.prompt_builder.generate_random_array", return_value=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10]):
        prompt = build_turn_prompt_v2(level_data, "move north")

    assert "You are a fast, strict roguelike state updater" in prompt
    assert "Respond **ONLY** inside <response>" in prompt
    assert "### Data Interpretation" not in prompt and "### Grid Reasoning" not in prompt and "### Sprite Appearance Check" not in prompt
    assert "### Player View" in prompt
    assert "### Optional Object Updates" in prompt
    assert "### Grid Delta" in prompt
    assert "### Ending Status" in prompt
    assert (
        "A player can take an open or unlocked exit from the exit tile itself or from any "
        "Chebyshev-adjacent tile (distance <= 1, including diagonals)."
    ) in prompt
    assert "move north" in prompt
    assert "RandomData" in prompt
    # The patched random value must appear
    assert "[1, 2, 3, 4, 5, 6, 7, 8, 9, 10]" in prompt or '"1"' in prompt  # structure is present


def test_turn_prompt_prefix_cache_layout():
    """Instructions stay static; Rules precedes any per-turn Data fields."""
    level_data = {
        "objects": {
            "PlayerBody": {
                "z_index": 500,
                "in_grid": True,
                "state": "Healthy warrior (20 health)",
                "sprite_description": "armored adventurer",
            }
        },
        "grid": [["Floor"] * 10 for _ in range(10)],
        "behaviors": {"Movement": "Move one tile.", "ActionValidity": "Allow plausible actions."},
    }

    with patch("core.prompts.prompt_builder.generate_random_array", return_value=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10]):
        north = build_turn_prompt_v2(level_data, "move north")
        south = build_turn_prompt_v2(level_data, "move south")

    assert "You may only choose keys from this exact list:" not in north
    assert "Always include that body key and that player's Inventory key, even if `Inventory.state` is empty." in north
    assert "`PersistencyKeys` may only use `Rules` keys and `Object Names` in Data." in north
    assert '"NewLevel": "" or exact level stem' in north
    assert '"Transitions"' not in north

    data_idx = north.index("\nData:\n")
    rules_idx = north.index("- Rules:", data_idx)
    names_idx = north.index("- Object Names:", data_idx)
    objects_idx = north.index("- Objects:", data_idx)
    command_idx = north.index("- Command:", data_idx)
    random_idx = north.index("- RandomData:", data_idx)

    assert rules_idx < names_idx < objects_idx < command_idx < random_idx

    prefix_end = min(len(north), len(south))
    shared = 0
    while shared < prefix_end and north[shared] == south[shared]:
        shared += 1
    assert shared > rules_idx
    assert "- Rules:" in north[:shared]


def test_pretty_json_grid_special_case():
    """The 10x10 grid pretty-printer (with labeled rows) must match legacy behavior exactly."""
    from core.prompts.prompt_builder import _pretty_json

    # Minimal 10x10 grid of strings (the exact shape the builder receives)
    grid = [["Floor"] * 10 for _ in range(10)]
    grid[3][4] = "Floor;PlayerBody"

    pretty = _pretty_json(grid)

    # The special 10x10 path must produce the labeled structure
    assert '"grid_size": "10x10 (row 0 = top, row 9 = bottom | col 0 = left, col 9 = right)"' in pretty
    assert '"row": 3' in pretty
    assert '"cells":' in pretty
    assert "Floor;PlayerBody" in pretty
    # It must be valid JSON with indentation
    assert pretty.startswith("{\n") or pretty.startswith('{\r\n')


def test_arrival_prompt_is_a_turn_prompt_with_carried_context():
    """Arrival = the normal turn format plus the previous room's handoff and the opening text."""
    from core.prompts.prompt_builder import ARRIVAL_COMMAND, build_arrival_prompt

    level_data = load_v2_level("treasure_dungeon_level_2")
    with patch("core.prompts.prompt_builder.generate_random_array", return_value=[1] * 10):
        prompt = build_arrival_prompt(level_data, "Player is PlayerBody, left through the east door.",
                                      ["PlayerBody", "Inventory"], "A mosaic atrium.", revisit=True)
        turn = build_turn_prompt_v2(
            level_data, ARRIVAL_COMMAND, chain=False, reasoning=None, reaction_window=True,
        )
        placed = build_arrival_prompt(
            level_data, "Player is PlayerBody, left through the east door.",
            ["PlayerBody", "Inventory"], "A mosaic atrium.", revisit=True,
            previous_level_id="00_one_tool",
        )
    assert prompt.startswith(turn)
    assert "The player came from" not in prompt
    assert "The player came from '00_one_tool'." in placed
    assert "Place the player at the exit that leads back to '00_one_tool'." in placed
    assert "When `NewLevel` is empty, `PersistencyKeys` is `[]` and `MessageToNewLevel` is `\"\"`." in prompt
    assert "Always fill `MessageToNewLevel`." in prompt
    assert "Always include that body key and that player's Inventory key, even if `Inventory.state` is empty." in prompt
    assert "Describe how the player left in this room's terms, including the exit used." in prompt
    assert "Do not say where they stand in the next room." in prompt
    for text in ("### Player View", "### Reaction Window", "### Grid Delta", "### Ending Status",
                 "### CARRIED CONTEXT FROM PREVIOUS LEVEL:\nPlayer is PlayerBody, left through the east door.",
                 "Carried over (PersistencyKeys): PlayerBody, Inventory.",
                 "### ROOM'S OPENING TEXT:\nA mosaic atrium.", "a return visit",
                 "describe the arrival in your own words, continuing from how the player left; the opening text is only a source of facts."):
        assert text in prompt
    # Mode-specific sections (Reaction Window) now follow RandomData so tick and arrival share a prefix.
    assert prompt.index("### Player View") < prompt.index("### Optional Object Updates") < prompt.index("- RandomData:")
    assert prompt.index("- RandomData:") < prompt.rindex("### Reaction Window")
    with patch("core.prompts.prompt_builder.generate_random_array", return_value=[1] * 10):
        shared = build_arrival_prompt(
            level_data, "Player is PlayerBody, left through the east door.",
            ["PlayerBody", "Inventory"], "A mosaic atrium.", revisit=True,
            previous_level_id="00_one_tool", shared_room=True,
        )
    assert "Do not return a Full Grid." in shared
    assert "leave ### Grid Delta as {}" not in shared
    assert "Do not move, remove, rewrite, or relocate any other player already in this room" in shared
    assert "The arriving player is not yet on the Grid" in shared
    assert "If the doorway or arrival tile is occupied, place the arriver on a nearby open tile." in shared


def test_persistent_turn_prompt_asks_for_independent_transitions():
    level_data = {
        "objects": {"Player_1": {"z_index": 500, "in_grid": True, "state": "traveler", "sprite_description": "traveler"}},
        "grid": [["Floor"] * 10 for _ in range(10)],
        "behaviors": {"Movement": "Move one tile."},
        "persistent_shared_room": True,
    }
    with patch("core.prompts.prompt_builder.generate_random_array", return_value=[1] * 10):
        prompt = build_turn_prompt_v2(level_data, "move west", persistent=True)
    assert '"Transitions": [ {"TargetLevel": "", "PersistencyKeys": [], "MessageToNewLevel": ""}, ... ]' in prompt
    assert "`TargetLevel` is the exact stem of the destination room." in prompt
    assert "`Transitions` is `[]` when nothing leaves this room and no cross-room signal is sent this tick." in prompt
    assert "Add one entry for each player who leaves, even when several leave for the same room." in prompt
    assert "Add one entry when a non-player object or NPC leaves through an exit." in prompt
    assert "Add one entry with empty PersistencyKeys and a filled MessageToNewLevel when an event in this room would be noticed in an adjacent room through an exit" in prompt
    assert "Players with no entry stay in this room." in prompt
    assert '"EndedPlayers": [] or body keys whose run ended this tick' in prompt
    assert "When `NewLevel` is empty, `PersistencyKeys` is `[]`" not in prompt


def test_arrival_prompt_follows_the_turn_reasoning_setting(monkeypatch):
    """Arrivals use the same reasoning switch as a normal tick, and still ask for a window."""
    from core.prompts.prompt_builder import build_arrival_prompt

    data = {"objects": {}, "grid": [], "behaviors": {}, "states": {}}
    monkeypatch.delenv("TURN_REASONING_SECTION", raising=False)
    on = build_arrival_prompt(data, "", [], "", False)
    assert "### Reasoning" in on and "### Reaction Window" in on
    assert on.index("### Player View") < on.index("### Reaction Window")
    monkeypatch.setenv("TURN_REASONING_SECTION", "off")
    off = build_arrival_prompt(data, "", [], "", False)
    assert "### Reasoning" not in off and "### Reaction Window" in off
    assert "Do not accept player commands" in off
    assert "The player came from" not in off


def test_event_arrival_prompt_does_not_assume_a_player_arrived():
    from core.prompts.prompt_builder import EVENT_ARRIVAL_COMMAND, build_arrival_prompt

    data = {
        "objects": {"TownElder": {"z_index": 400, "in_grid": True, "state": "elder", "sprite_description": "elder"}},
        "grid": [["Floor"]],
        "behaviors": {},
        "persistent_shared_room": True,
    }
    with patch("core.prompts.prompt_builder.generate_random_array", return_value=[1] * 10):
        prompt = build_arrival_prompt(
            data, "TownElder fled east.", ["TownElder"], "A tavern.", True,
            previous_level_id="10_oakhaven_square", shared_room=True, event=True,
        )
        signal = build_arrival_prompt(
            data, "A shout carries from the square.", [], "A tavern.", True,
            previous_level_id="10_oakhaven_square", shared_room=True, event=True,
        )
    assert EVENT_ARRIVAL_COMMAND in prompt
    assert "the player's arrival" not in prompt
    assert "The player came from" not in prompt
    assert "This turn is an arrival or cross-room event from another room" in prompt
    assert "This came from '10_oakhaven_square'." in prompt
    assert "An event is happening here now, across the whole room: apply it at full strength" in signal
    assert "Place what physically arrived at the exit that leads back to '10_oakhaven_square'" in signal
    assert "Carried over (PersistencyKeys): none." in signal
    assert "Leave NewLevel empty." not in prompt
    assert "If the reaction sends an object or NPC through an exit or carries a signal onward, report it in Transitions; otherwise leave Transitions as []." in prompt
    assert 'Set "Continue": true only while an off-screen reaction in this room is still in motion' in prompt
    assert 'otherwise leave "Continue": false' in prompt
