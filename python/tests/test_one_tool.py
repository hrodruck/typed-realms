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
    "if they are protected from it for now. When Next Actions lists an action for every player and the next step for each is walking, the next tick gives the players 2 seconds to type instead, even in danger. Otherwise, when no player is in immediate danger and Next Actions lists an action for every player, it gives 8 seconds. Write that many seconds under ### Reaction Window."
)

EXIT_TYPING_WINDOW = (
    "The next tick gives the players 60 seconds to type. When Next Actions lists an action for every player and the next step for each is walking, the next tick gives the players 2 seconds to type instead, even in danger. Otherwise, when no player is in immediate danger and Next Actions lists an action for every player, it gives 8 seconds. Write that many seconds under ### Reaction Window."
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
    "A first failure costs 4 health and gives 'petrifying'; a second costs another 4 health and worsens it to 'badly petrifying'; "
    "a third fully petrifies them and drops their health to 0. Petrifying never wears off on its own. "
    "Anyone avoids the gaze by not seeing the gazer's eyes, whether by looking away, closing their eyes, "
    "being covered, or holding a reflective surface in hand. "
    "A reflective surface held in hand while the gaze is active also sends the gaze back: "
    "the gazer sees their own eyes and makes the Hard check, even if its holder cannot see. "
    "Each failed check advances that creature's petrification."
)

DIAGONAL_MOVE = (
    "Move in any direction, diagonals included, up to 3 tiles per action; a straight step costs 1 tile "
    "and a diagonal step costs 2. A diagonal step is allowed even past the corner of an obstacle."
)
ONE_ACTION_MOVE = "a Move of up to 3 tiles"

DANGER_MARK = (
    "DangerMarks are not part of the game world. They are a UI overlay that shows the player which tiles "
    "are threatened. Adding or removing an overlay never changes the objects under it. Nothing in the world can touch, block or be blocked by them, and they do not appear, "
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
                                              "'(summoned by <player>)' wherever it is, carried or not. A new summon always "
                                              "removes that player's previous one, wherever it is.")
        assert "it starts in that player's inventory, ready in hand. If it is meant to be worn, the player wears it and its inventory entry says so." in rules["SummonRule"]
        raw = (LEVELS / f"{name}.json").read_text(encoding="utf-8")
        assert "SummonedItem" not in raw and "Summoned item" not in raw


def test_medusa_gaze_and_danger_marks():
    rules = _behaviors("one_tool_medusa")
    assert rules["PetrifyingGaze"] == PETRIFYING_GAZE
    assert rules["DangerMark"] == DANGER_MARK


def test_one_tool_rooms_allow_diagonal_movement():
    remaining = {
        "00_one_tool": (
            " Write the moving RigidBody only on the cell where it stops. "
            "Never list a player's body on two coordinates. Movement cannot pass through another RigidBody."
        ),
        "one_tool_medusa": " Cannot pass through RigidBodies.",
        "one_tool_east": " Cannot pass through RigidBodies.",
        "one_tool_west": " Cannot pass through RigidBodies.",
        "one_tool_exit": " Cannot pass through RigidBodies.",
    }
    for name in ROOMS:
        rules = _behaviors(name)
        assert ONE_ACTION_MOVE in rules["OneAction"]
        assert "Manhattan" not in rules["OneAction"]
        assert rules["Movement"] == DIAGONAL_MOVE + remaining[name]
        assert "Manhattan" not in rules["Movement"]
    rat = _behaviors("00_one_tool")["Rat"]
    assert "2 Manhattan tiles" in rat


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
        assert keys[keys.index("FailureHint") + 1] == "Crafting"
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


CRAFTING = (
    "Making something takes fitting materials and tools, and uses up the materials. "
    "A magical result also needs genuine ingredients and a proper workplace found in the world, "
    "and is a Hard check. Summoned objects can serve as tools, never as those ingredients."
)
ALLIES = (
    "An ally may move through the player's tile but never stops there or where it blocks the way. "
    "Allies cooperate without a social check; other checks still apply. When an ally is freed or restored, "
    "it stands on its own."
)
MAREN = (
    "Maren is an alchemist this prison held for her craft. She finished a stone-to-flesh serum, hid it in "
    "the cold wash basin of her lab west of the Medusa's hall, then faced the Medusa without it and was "
    "petrified. She knows her lab, that the way out lies north past the watch, and that the prison holds "
    "strange or dangerous beings. Beyond that and what her state records, she says plainly when she doesn't know."
)
REALM_HOTKEYS = [
    "Attack the nearest creature",
    "Dodge away from the nearest threat",
    "Hide in the nearest cover",
    "Look around",
]


def test_playtest_rule_updates_in_every_one_tool_room():
    for name in ROOMS:
        data = json.loads((LEVELS / f"{name}.json").read_text(encoding="utf-8"))
        rules = data["Behaviors"]
        keys = list(rules)
        assert data["Hotkeys"] == REALM_HOTKEYS
        assert "An action that can't work without something the player lacks, and that nothing at hand can replace, is rejected. " in rules["ActionValidity"]
        assert rules["Crafting"] == CRAFTING
        assert rules["Allies"] == ALLIES
        assert keys[keys.index("OtherCharacters") + 1] == "Allies"
        assert "plus anything either side promised or revealed" in rules["OtherCharacters"]
        assert rules["OtherCharacters"].endswith(
            "Lasting outcomes, such as an agreement or a change of allegiance, go in the character's state, not only in its Remembers note."
        )
        assert rules["Narration"].endswith(
            "Outside the required closing lines, use everyday words, never object keys, coordinates or rule terms. "
            "Don't remark on what stayed unchanged. Use a character's name only if the player has heard it, "
            "and note in that character's state when they learn it."
        )
        assert "every living creature with health (named as the player knows it)" in rules["PlayerView"]
        if name == "00_one_tool":
            assert "Maren" not in rules
            assert "Serum" not in rules
        else:
            assert keys[keys.index("Serum") + 1] == "Maren"
            assert rules["Maren"] == MAREN
    west = json.loads((LEVELS / "one_tool_west.json").read_text(encoding="utf-8"))["Behaviors"]["Investigation"]
    assert "she hid it in the cold wash basin" in west
    assert "usual cache and will not write the place" not in west
    assert "yields only flavor, except ordinary materials gathered for Crafting:" in west
    east = json.loads((LEVELS / "one_tool_east.json").read_text(encoding="utf-8"))["Behaviors"]["Poltergeist"]
    assert "When the player speaks to it, it answers what was asked, in character. Early on, let slip in its own words that it is bored and open to a bargain." in east
    assert "In a couple of those taunts" not in east
    guard = json.loads((LEVELS / "one_tool_exit.json").read_text(encoding="utf-8"))["Behaviors"]["Guard"]
    assert "Any other approach that exploits their complacency, such as a bluff, is Hard, and the outcome follows from that approach." in guard
    assert "A bluff that uses their complacency is also Moderate." not in guard
