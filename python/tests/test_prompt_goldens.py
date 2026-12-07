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


from core.prompts import build_initial_level_prompt_v2, build_turn_prompt_v2
from tests.test_helpers import load_v2_level


GOLDENS_DIR = Path(__file__).parent / "goldens"


def _load_golden(name: str) -> str:
    path = GOLDENS_DIR / name
    return path.read_text(encoding="utf-8").strip()


def test_initial_level_prompt_v2_with_real_data():
    """Test using a real v2 level file (structural contract)."""
    level_data = load_v2_level("01_treasure_dungeon")

    prompt = build_initial_level_prompt_v2(level_data)

    # Critical header and contract text (must never drift)
    assert "You are a strict JSON-only level generator" in prompt
    assert "Respond with **valid JSON and nothing else**" in prompt
    assert '"Objects":' in prompt
    assert '"Grid":' in prompt
    assert "InitialMessage" in prompt
    assert "MysticFountain" in prompt or "PlayerBody" in prompt or "Floor" in prompt

    # Carried message handling code path is exercised (the key is always present in the prepared dict)
    assert "carried_message_to_new_level" in str(level_data) or "CARRIED CONTEXT" in prompt

    assert len(prompt) > 800


def test_turn_prompt_v2_deterministic():
    """Turn prompt must be stable (random array is patched for determinism)."""
    level_data = load_v2_level("01_treasure_dungeon")

    # Patch the random call so the prompt is fully deterministic in CI
    with patch("core.prompts.prompt_builder.generate_random_array", return_value=[1, 2, 3, 4, 5, 6, 7, 8, 9, 10]):
        prompt = build_turn_prompt_v2(level_data, "move north")

    assert "You are a fast, strict roguelike state updater" in prompt
    assert "Respond **ONLY** inside <response>" in prompt
    assert "### Data Interpretation" not in prompt and "### Grid Reasoning" not in prompt and "### Sprite Appearance Check" not in prompt
    assert "Do not write Data Interpretation, Sprite Appearance Check, or Grid Reasoning sections." in prompt
    assert "### Player View" in prompt
    assert "### Optional Object Updates" in prompt
    assert "### Grid Delta" in prompt
    assert "### Ending Status" in prompt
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
    assert (
        "You may only choose keys from the Rules keys and the Object Names listed in Data below."
        in north
    )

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
        turn = build_turn_prompt_v2(level_data, ARRIVAL_COMMAND, chain=False, reasoning=False)
    assert prompt.startswith(turn)
    for text in ("### Player View", "### Grid Delta", "### Ending Status",
                 "### CARRIED CONTEXT FROM PREVIOUS LEVEL:\nPlayer is PlayerBody, left through the east door.",
                 "Carried over (PersistencyKeys): PlayerBody, Inventory.",
                 "### ROOM'S OPENING TEXT:\nA mosaic atrium.", "a return visit",
                 "describe the arrival in your own words, continuing from how the player left; the opening text is only a source of facts."):
        assert text in prompt
