import json
from pathlib import Path

from core.parser.response_parser import ResponseParser
from core.prompts.prompt_builder import build_arrival_prompt, build_turn_prompt_v2

LEVELS = Path(__file__).resolve().parents[1] / "levels"
ROOMS = [
    "00_prompt_warrior",
    "prompt_warrior_medusa",
    "prompt_warrior_west",
    "prompt_warrior_east",
    "prompt_warrior_exit",
]
OTHERS = ["00_one_tool", "one_tool_medusa", "11_one_tool_2"]


def _level(name: str, flag: bool) -> dict:
    data = json.loads((LEVELS / f"{name}.json").read_text(encoding="utf-8"))
    return {
        "objects": data["Objects"],
        "grid": data["Grid"],
        "behaviors": data["Behaviors"],
        "one_tool_3": flag,
    }


def test_one_tool_3_prompt_is_json_and_other_realms_keep_headers():
    flagged = build_turn_prompt_v2(_level("00_prompt_warrior", True), "look", chain=True, fixed_tick=True)
    assert "Respond **ONLY** with one JSON object" in flagged
    assert "<response>" not in flagged
    assert "### Player View" not in flagged
    assert "\nmoves\n" not in flagged
    assert "Use moves to relocate objects" not in flagged
    assert "\ngrid_delta\n" in flagged
    assert flagged.index("player_view") < flagged.index("Data:")

    arrival = build_arrival_prompt(_level("00_prompt_warrior", True), "", [], "hello", False)
    assert "<response>" not in arrival
    assert "full_grid" in arrival

    for name in OTHERS:
        plain = build_turn_prompt_v2(_level(name, False), "look", chain=True)
        assert "Respond **ONLY** inside <response> ... </response> using the exact headers below." in plain
        assert "### Player View" in plain
        assert "\nmoves\n" not in plain
        assert "one JSON object using the exact keys" not in plain
        assert "Cells changed by moves are handled by the engine" not in plain


def test_json_reply_maps_to_header_sections_and_header_parser_is_unchanged():
    parser = ResponseParser()
    reply = {
        "reasoning": "checked the path",
        "player_view": "You cross the room.",
        "object_updates": {"Rat": None},
        "grid_delta": {"2,2": "Floor;Rope"},
        "ending_status": {"HasEnded": False, "HasWon": False, "HasLost": False},
        "next_actions": "",
        "reaction_window": 8,
    }
    fenced = "```json\n" + json.dumps(reply) + "\n```"
    sections = parser.parse_response_sections(fenced, json_reply=True)
    assert sections["parse_failed"] is False
    assert sections["player_view"] == "You cross the room."
    assert sections["object_updates"] == {"Rat": None}
    assert sections["grid_delta"] == {"2,2": "Floor;Rope"}
    assert sections["reaction_window_ms"] == 8000
    assert sections["raw_reasoning"] == "checked the path"

    header = (
        "<response>\n### Player View\nYou wait.\n\n"
        "### Optional Object Updates\n{}\n\n### Grid Delta\n{}\n\n"
        "### Ending Status\n{\"HasEnded\": false}\n</response>"
    )
    old = parser.parse_response_sections(header)
    assert old["player_view"] == "You wait."
    assert old["parse_failed"] is False


def _state():
    grid = [["Floor" for _ in range(10)] for _ in range(10)]
    grid[4][1] = "Floor;PlayerBody"
    grid[1][8] = "Floor;Chest"
    return {
        "objects": {
            "Floor": {"z_index": 0},
            "PlayerBody": {"z_index": 5, "in_grid": True},
            "Chest": {"z_index": 2, "in_grid": True},
            "Rat": {"z_index": 3, "in_grid": True},
        },
        "grid": grid,
        "one_tool_3": True,
    }


def test_grid_delta_relocates_and_null_delete_still_works():
    parser = ResponseParser()
    sections = parser.parse_response_sections(json.dumps({
        "player_view": "You arrive beside the chest.",
        "object_updates": {"Rat": None},
        "moves": [{"object": "PlayerBody", "to": [8, 8]}],
        "grid_delta": {"4,1": "Floor", "1,8": "Floor;Chest;PlayerBody", "6,6": "Floor;Rope"},
        "ending_status": {},
    }), json_reply=True)
    state = _state()
    state["grid"][7][7] = "Floor;Rat"
    out = parser.process_response_data(state, sections)
    grid = out["current_grid"]
    assert "PlayerBody" not in grid[4][1]
    assert grid[1][8] == "Floor;Chest;PlayerBody"
    assert "PlayerBody" not in grid[8][8]
    assert grid[6][6] == "Floor;Rope"
    assert "Rat" not in out["current_objects"]
    assert "Rat" not in grid[7][7]
