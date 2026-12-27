"""Unit tests for the v2 ResponseParser."""

import json

import pytest

from core.parser import ResponseParser


@pytest.fixture
def parser() -> ResponseParser:
    return ResponseParser()


def test_parse_basic_object_updates(parser: ResponseParser):
    response = """
<response>
### Reasoning
The player moved north.

### Player View
You move north.

### Optional Object Updates
{
  "PlayerBody": {
    "z_index": 500,
    "in_grid": true,
    "state": "Healthy warrior (19 health)",
    "sprite_description": "armored adventurer with flowing red cape"
  }
}

### Grid Delta
{
  "4,3": "Floor;PlayerBody"
}

### Ending Status
{
  "HasEnded": false,
  "NewLevel": ""
}
</response>
"""

    sections = parser.parse_response_sections(response)
    assert sections["parse_failed"] is False
    assert "PlayerBody" in sections["object_updates"]

    level_data = {
        "objects": {
            "PlayerBody": {"state": "Healthy warrior (20 health)", "z_index": 500}
        },
        "grid": [["Floor"] * 10 for _ in range(10)],
    }

    processed = parser.process_response_data(level_data, sections)

    assert processed["current_objects"]["PlayerBody"]["state"] == "Healthy warrior (19 health)"
    assert processed["current_grid"][4][3] == "Floor;PlayerBody"


def test_partial_object_updates_merge_existing_fields(parser: ResponseParser):
    """Optional Object Updates must patch fields, not replace the whole object."""
    level_data = {
        "objects": {
            "WhiteKnight1": {
                "z_index": 450,
                "in_grid": True,
                "state": "WhiteKnight; on square b1; alive",
                "sprite_description": "White Staunton chess knight",
            },
            "ChessClock": {
                "z_index": 0,
                "in_grid": False,
                "state": "Active side: White; fullmove: 1; White in check: no; Black in check: no; game status: in progress",
                "sprite_description": "",
            },
        },
        "grid": [["Floor"] * 10 for _ in range(10)],
        "states": {
            "ChessClock": "Active side: White; fullmove: 1; White in check: no; Black in check: no; game status: in progress",
        },
    }
    sections = {
        "object_updates": {
            "WhiteKnight1": {
                "in_grid": True,
                "state": "WhiteKnight; on square c3; alive",
            },
            "ChessClock": {
                "state": "Active side: Black; fullmove: 1; White in check: no; Black in check: no; game status: in progress",
            },
            "NewRemnant": {
                "z_index": 100,
                "in_grid": True,
                "state": "rubble",
                "sprite_description": "broken stone",
            },
        },
        "grid_delta": {},
        "ending_status": {},
        "player_view": "",
    }

    processed = parser.process_response_data(level_data, sections)
    knight = processed["current_objects"]["WhiteKnight1"]
    clock = processed["current_objects"]["ChessClock"]

    assert knight["state"] == "WhiteKnight; on square c3; alive"
    assert knight["in_grid"] is True
    assert knight["z_index"] == 450
    assert knight["sprite_description"] == "White Staunton chess knight"

    assert clock["state"].startswith("Active side: Black")
    assert clock["z_index"] == 0
    assert clock["in_grid"] is False
    assert clock["sprite_description"] == ""
    assert processed["current_states"]["ChessClock"].startswith("Active side: Black")

    remnant = processed["current_objects"]["NewRemnant"]
    assert remnant["z_index"] == 100
    assert remnant["state"] == "rubble"


def test_ending_status_extraction(parser: ResponseParser):
    response = """
<response>
### Optional Object Updates
{}

### Ending Status
{
  "HasEnded": true,
  "HasWon": true,
  "HasLost": false,
  "NewLevel": "treasure_dungeon_level_2",
  "PersistencyKeys": ["PlayerBody", "Blessing"],
  "MessageToNewLevel": "Player has a blessing and is at full health."
}
</response>
"""

    sections = parser.parse_response_sections(response)
    processed = parser.process_response_data({}, sections)

    assert processed["has_ended"] is True
    assert processed["has_won"] is True
    assert processed["new_level"] == "treasure_dungeon_level_2"
    assert "PlayerBody" in processed["persistency_keys"]


def test_grid_delta_application(parser: ResponseParser):
    level_data = {
        "grid": [
            ["Floor", "Wall"],
            ["Wall", "Floor"],
        ]
    }

    sections = {
        "grid_delta": {"0,1": "Floor;PlayerBody"},
        "object_updates": {},
        "ending_status": {},
        "player_view": "",
    }

    processed = parser.process_response_data(level_data, sections)
    assert processed["current_grid"][0][1] == "Floor;PlayerBody"


# --- New tests added during Phase 2 unit test completion push ---


def test_extract_player_view_isolation(parser: ResponseParser):
    """extract_player_view (used for clean snapshot loads) should return only the narrative."""
    raw = """
<response>
### Reasoning
Secret internal thought.

### Player View
You see a mysterious fountain. The water glows.

### Optional Object Updates
{}

### Ending Status
{"HasEnded": false}
</response>
"""
    view = parser.extract_player_view(raw)
    assert "You see a mysterious fountain" in view
    assert "Secret internal thought" not in view
    assert "Optional Object Updates" not in view


def test_extract_response_body_strips_tags(parser: ResponseParser):
    raw = """<response>
### Player View
You see a fountain.
</response>"""
    body = parser.extract_response_body(raw)
    assert "<response>" not in body
    assert "</response>" not in body
    assert "### Player View" in body
    assert "You see a fountain." in body


def test_extract_response_body_empty_or_missing(parser: ResponseParser):
    assert parser.extract_response_body("") == ""
    assert parser.extract_response_body(None) == ""  # type: ignore[arg-type]


def test_extract_player_view_empty_or_missing(parser: ResponseParser):
    assert parser.extract_player_view("") == ""
    assert parser.extract_player_view(None) == ""  # type: ignore[arg-type]

    # No Player View section at all
    raw = "<response>\n### Reasoning\nNothing to see.\n</response>"
    assert parser.extract_player_view(raw) == ""


def test_malformed_and_missing_sections(parser: ResponseParser):
    """Parser should be robust to garbage input (important for real LLM output)."""
    garbage = "This is not a valid response at all <response> random stuff"
    sections = parser.parse_response_sections(garbage)
    assert sections["parse_failed"] is True  # missing ### Player View is a real parse failure
    assert sections["object_updates"] == {}
    assert sections["grid_delta"] == {}
    assert sections["ending_status"] == {}

    # Missing ending status entirely
    no_ending = """
<response>
### Player View
You wait.
### Optional Object Updates
{}
### Grid Delta
{}
</response>
"""
    sections = parser.parse_response_sections(no_ending)
    processed = parser.process_response_data({}, sections)
    assert processed["has_ended"] is False
    assert processed["new_level"] == ""


def test_complex_ending_status_with_persistency(parser: ResponseParser):
    """Full transition payload including PersistencyKeys and MessageToNewLevel."""
    response = """
<response>
### Player View
You descend into darkness.

### Optional Object Updates
{"PlayerBody": {"state": "Healthy (18 health)"}}

### Ending Status
{
  "HasEnded": false,
  "NewLevel": "treasure_dungeon_level_2.json",
  "PersistencyKeys": ["PlayerBody", "GoldenShovel"],
  "MessageToNewLevel": "The player carries the golden shovel and a blessing."
}
</response>
"""
    sections = parser.parse_response_sections(response)
    processed = parser.process_response_data({}, sections)

    assert processed["new_level"] == "treasure_dungeon_level_2"  # normalized, .json stripped
    assert "PlayerBody" in processed["persistency_keys"]
    assert "GoldenShovel" in processed["persistency_keys"]
    assert "blessing" in processed["message_to_new_level"].lower()
    assert processed["transitions"] == [{
        "new_level": "treasure_dungeon_level_2",
        "persistency_keys": ["PlayerBody", "GoldenShovel"],
        "message_to_new_level": processed["message_to_new_level"],
    }]


def test_ending_status_transitions_list(parser: ResponseParser):
    """Persistent rooms report each leaving player as their own Transitions entry."""
    response = """
<response>
### Player View
Ann leaves west; Bo is shoved east.

### Optional Object Updates
{}

### Ending Status
{
  "HasEnded": false,
  "HasWon": false,
  "HasLost": false,
  "EndedPlayers": [],
  "Transitions": [
    {"TargetLevel": "oakhaven_market.json", "PersistencyKeys": ["Player_1", "Inventory"], "MessageToNewLevel": "Player_1 left through WestExit."},
    {"TargetLevel": "oakhaven_gate", "PersistencyKeys": ["Bo", "Bo_Inventory"], "MessageToNewLevel": "Bo was pushed through NorthExit."}
  ]
}
</response>
"""
    processed = parser.process_response_data({}, parser.parse_response_sections(response))
    assert [t["target_level"] for t in processed["transitions"]] == ["oakhaven_market", "oakhaven_gate"]
    assert processed["transitions"][1]["persistency_keys"] == ["Bo", "Bo_Inventory"]
    assert processed["ended_players"] == []
    assert processed["new_level"] == "oakhaven_market"


def test_json_cleaning_and_safe_parsers(parser: ResponseParser):
    """Direct coverage of the private helpers (used heavily in real flows)."""
    fenced = '### Optional Object Updates\n```json\n{"foo": 1}\n```'
    cleaned = parser._clean_json_section(fenced)
    assert json.loads(cleaned) == {"foo": 1}

    spaced = '### Grid Delta\n``` json\n{"1,2": "Floor"}\n```'
    assert json.loads(parser._clean_json_section(spaced)) == {"1,2": "Floor"}

    # Safe parser on bad input
    assert parser._safe_parse_json_object("not json at all") == {}
    assert parser._safe_parse_json_object("") == {}
    assert parser._safe_parse_json_object("[]") == {}  # not a dict

    # Safe array parser
    assert parser._safe_parse_json_array('["a", "b"]') == ["a", "b"]
    assert parser._safe_parse_json_array("not an array") == []


def test_fenced_json_sections_parse(parser: ResponseParser):
    response = """
<response>
### Player View
You drink.

### Optional Object Updates
```json
{"WaterSlime": {"state": "5 health; alive", "sprite_description": "bluish slime"}}
```

### Grid Delta
```JSON
{"4,4": "Floor;WaterSlime"}
```

### Ending Status
``` json
{"HasEnded": false, "NewLevel": ""}
```
</response>
"""
    sections = parser.parse_response_sections(response)
    assert sections["object_updates"]["WaterSlime"]["sprite_description"] == "bluish slime"
    assert sections["grid_delta"]["4,4"] == "Floor;WaterSlime"
    assert sections["ending_status"]["HasEnded"] is False
    assert sections["player_view"] == "You drink."


def test_split_two_response_blocks_are_merged(parser: ResponseParser):
    """A narrator that closes </response> after Reasoning must not drop the later block."""
    response = """
<response>
### Reasoning
The player found the exit and the run is won.
</response>
<response>
### Player View
You step into the light. The dungeon is behind you.

### Grid Delta
{
  "1,1": "Floor"
}

### Ending Status
{
  "HasEnded": true,
  "HasWon": true,
  "HasLost": false,
  "NewLevel": "",
  "PersistencyKeys": [],
  "MessageToNewLevel": ""
}
</response>
"""
    sections = parser.parse_response_sections(response)
    assert sections["parse_failed"] is False
    assert "found the exit" in sections["raw_reasoning"]
    assert "You step into the light" in sections["player_view"]
    assert sections["grid_delta"]["1,1"] == "Floor"
    assert sections["ending_status"]["HasWon"] is True
    processed = parser.process_response_data(
        {"grid": [["Floor"] * 10 for _ in range(10)]}, sections
    )
    assert processed["has_won"] is True
    assert processed["player_view"]


def test_unclosed_trailing_response_block_is_kept(parser: ResponseParser):
    response = (
        "<response>\n### Reasoning\nSplit reply.\n</response>\n"
        "<response>\n### Player View\nThe door opens.\n\n### Grid Delta\n{}\n"
    )
    sections = parser.parse_response_sections(response)
    assert sections["parse_failed"] is False
    assert sections["player_view"] == "The door opens."
    assert "Split reply" in sections["raw_reasoning"]


def test_missing_or_empty_player_view_is_parse_failed(parser: ResponseParser):
    missing = """
<response>
### Reasoning
Nothing visible.
### Grid Delta
{}
### Ending Status
{"HasEnded": false, "HasWon": false}
</response>
"""
    empty = """
<response>
### Player View

### Grid Delta
{}
### Ending Status
{"HasEnded": false}
</response>
"""
    whitespace = "<response>\n### Player View\n   \n\n### Grid Delta\n{}\n</response>"
    for raw in (missing, empty, whitespace):
        sections = parser.parse_response_sections(raw)
        assert sections["parse_failed"] is True
        assert not (sections.get("player_view") or "").strip()


def _ending_continue_response(ending_json: str) -> str:
    return (
        "<response>\n### Player View\nThe room reacts.\n\n### Grid Delta\n{}\n\n"
        f"### Ending Status\n{ending_json}\n</response>"
    )


def test_continue_defaults_false_when_omitted(parser: ResponseParser):
    sections = parser.parse_response_sections(_ending_continue_response('{"HasEnded": false}'))
    processed = parser.process_response_data({"objects": {}, "grid": [["Floor"] * 10 for _ in range(10)]}, sections)
    assert processed["continue"] is False


def test_continue_true_and_false_parse_as_booleans(parser: ResponseParser):
    level = {"objects": {}, "grid": [["Floor"] * 10 for _ in range(10)]}
    true_sections = parser.parse_response_sections(
        _ending_continue_response('{"HasEnded": false, "Continue": true}')
    )
    false_sections = parser.parse_response_sections(
        _ending_continue_response('{"HasEnded": false, "Continue": false}')
    )
    assert parser.process_response_data(level, true_sections)["continue"] is True
    assert parser.process_response_data(level, false_sections)["continue"] is False


def test_continue_ignores_non_boolean_values(parser: ResponseParser):
    sections = parser.parse_response_sections(
        _ending_continue_response('{"HasEnded": false, "Continue": "true"}')
    )
    processed = parser.process_response_data({"objects": {}, "grid": [["Floor"] * 10 for _ in range(10)]}, sections)
    assert processed["continue"] is False
