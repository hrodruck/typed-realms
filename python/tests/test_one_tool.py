"""One Tool realm rules: typing window, text style, and the Medusa gaze marks."""

import json
from pathlib import Path

from core.api.behaviors_validation import validate_behaviors_dict
from core.llm.scene_config import parse_scene_llm, parse_scene_tick_arrival

LEVELS = Path(__file__).resolve().parents[1] / "levels"
ROOMS = (
    "00_one_tool",
    "one_tool_east",
    "one_tool_west",
    "one_tool_medusa",
    "one_tool_exit",
)

TYPING_WINDOW = (
    "The next tick gives the players 30 seconds to type, or 60 seconds when any player is in immediate danger. "
    "A player is in immediate danger whenever a hostile creature is alive and close enough to harm them, "
    "or harm to them is marked or under way, even if they are not standing where the harm is shown and even "
    "if they are protected from it for now. When no player is in immediate danger and Next Actions lists an action for every player, the next tick gives the players 8 seconds to type instead. Write that many seconds under ### Reaction Window."
)

EXIT_TYPING_WINDOW = (
    "The next tick gives the players 60 seconds to type. When no player is in immediate danger and Next Actions lists an action for every player, the next tick gives the players 8 seconds to type instead. Write that many seconds under ### Reaction Window."
)

MEDUSA_TYPING_WINDOW = (
    TYPING_WINDOW
    + " Only on the players' very first arrival here, write 120 seconds. "
    "Returning after leaving is never a first arrival, so use the normal window."
)

BOLD = "For bold, use [b]...[/b]; never use markdown style asterisks for bold."

PETRIFYING_GAZE = (
    "Starting a gaze is the gazer's action; keeping it until it resolves spends none. "
    "It resolves on the next tick. Anyone still caught who can see the gazer's eyes makes a Hard check. "
    "A first failure costs 4 health and gives 'petrifying'; a second worsens it to 'badly petrifying'; "
    "a third fully petrifies them and drops their health to 0. Petrifying never wears off on its own. "
    "Anyone avoids the gaze by not seeing the gazer's eyes, whether by looking away, closing their eyes, "
    "being covered, or holding a reflective surface toward the gazer. "
    "A reflective surface held toward the gazer while the gaze is active also sends the gaze back: "
    "the gazer sees their own eyes and makes the Hard check, even if its holder cannot see. "
    "Each failed check advances that creature's petrification."
)

DANGER_MARK = (
    "DangerMarks are not part of the game world. They are a UI overlay that shows the player which tiles "
    "are threatened. Nothing in the world can touch, block or be blocked by them, and they do not appear, "
    "move, dissolve or fade as things in the scene. Player View may say which tiles are in danger, but never "
    "describes the marks themselves as happening in the world. A DangerMark is a thin hollow red square "
    "outline with an empty transparent center. When one is placed or moved, its sprite_description stays "
    'exactly "thin hollow red square outline, empty transparent center"; never rewrite it. '
    "Marks stay on the grid and only shift as the threatened area moves. Each tick the threatened area is "
    "where the threat reaches from its current position and facing: move the marks already there onto the "
    "new tiles. Do not remove them and add new ones. Add a mark only for a threatened tile that has none, "
    "and remove a mark only when its tile is no longer threatened. A DangerMark's z_index sits just above "
    "the terrain and below every object."
)


def _behaviors(name: str) -> dict:
    data = json.loads((LEVELS / f"{name}.json").read_text(encoding="utf-8"))
    return validate_behaviors_dict(data["Behaviors"])


def test_typing_window_and_bold_sentence_match_in_every_room():
    """The arrival tick sets the window. Only Medusa asks for 120 seconds, and only on the
    player's very first arrival there."""
    for name in ROOMS:
        rules = _behaviors(name)
        expected = {"one_tool_medusa": MEDUSA_TYPING_WINDOW, "one_tool_exit": EXIT_TYPING_WINDOW}.get(name, TYPING_WINDOW)
        assert rules["TypingWindow"] == expected
        assert "sends the player into the Medusa room" not in rules["TypingWindow"]
        assert BOLD in rules["TextStyle"]
        assert "do not use **." not in rules["TextStyle"]


def test_loss_and_summon_rules_are_per_player_in_every_room():
    for name in ROOMS:
        rules = _behaviors(name)
        assert rules["LossCondition"] == ("When every player's body is at 0 health, set HasEnded true, HasLost true. "
                                          "A player at 0 health is down and can't act until revived.")
        assert rules["SummonRule"].startswith("Each player may have one summoned object at a time, always tagged "
                                              "'(summoned by <player>)' wherever it is, carried or not; summoning a new one "
                                              "makes that player's previous one vanish wherever it is.")
        raw = (LEVELS / f"{name}.json").read_text(encoding="utf-8")
        assert "SummonedItem" not in raw and "Summoned item" not in raw


def test_medusa_gaze_and_danger_marks():
    rules = _behaviors("one_tool_medusa")
    assert rules["PetrifyingGaze"] == PETRIFYING_GAZE
    assert rules["DangerMark"] == DANGER_MARK


FAILURE_HINT = (
    "When an action fails because the player lacks a suitable object, or the one they used is unsuitable, "
    "say briefly why it failed and what kind of property would help, without naming a specific object. "
    "Then remind them they can summon another ordinary object."
)


def test_failure_hint_and_holding_cell_door():
    for name in ROOMS:
        data = json.loads((LEVELS / f"{name}.json").read_text(encoding="utf-8"))
        rules = data["Behaviors"]
        keys = list(rules)
        assert rules["FailureHint"] == FAILURE_HINT
        assert "plus any hint FailureHint calls for, followed by" in rules["ActionValidity"]
        if name == "00_one_tool":
            assert "DoorNudge" not in rules
            assert keys[keys.index("IronDoor") + 1] == "FailureHint"
            assert "Opening it bare-handed by sheer brute force requires a roll of 18 or more." not in rules["IronDoor"]
            assert data["Objects"]["IronDoor"]["state"].endswith("; can't be opened bare-handed")
        else:
            assert keys[keys.index("SummonRule") + 1] == "FailureHint"


def test_every_room_uses_medium_reasoning():
    for name in ROOMS:
        data = json.loads((LEVELS / f"{name}.json").read_text(encoding="utf-8"))
        assert data["LLM"] == {"reasoning_effort": "medium"}
        assert data["TickArrival"] == {"reasoning_effort": "medium"}
        llm = parse_scene_llm(data)
        arrival = parse_scene_tick_arrival(data)
        assert llm is not None and llm.reasoning_effort == "medium"
        assert arrival is not None and arrival.reasoning_effort == "medium"
        assert llm.provider is None and llm.model is None
        assert arrival.provider is None and arrival.model is None


def test_holding_cell_cot_sits_against_the_south_wall():
    data = json.loads((LEVELS / "00_one_tool.json").read_text(encoding="utf-8"))
    cot = data["Objects"]["Cot"]
    assert cot == {
        "z_index": 150,
        "in_grid": True,
        "state": "a narrow wooden cot with a thin straw mattress; solid; RigidBody",
        "sprite_description": "narrow wooden prison cot with a thin straw mattress",
    }
    assert data["Grid"][8][3] == "Floor;Cot"
    assert data["Grid"][0][4] == "IronDoor"
    placed = [
        (r, c)
        for r, row in enumerate(data["Grid"])
        for c, cell in enumerate(row)
        if "Cot" in cell.split(";")
    ]
    assert placed == [(8, 3)]
