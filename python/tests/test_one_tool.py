"""One Tool realm rules: typing window, text style, and the Medusa gaze marks."""

import json
from pathlib import Path

from core.api.behaviors_validation import validate_behaviors_dict

LEVELS = Path(__file__).resolve().parents[1] / "levels"
ROOMS = (
    "00_one_tool",
    "one_tool_east",
    "one_tool_west",
    "one_tool_medusa",
    "one_tool_exit",
)

TYPING_WINDOW = (
    "The next tick gives the player 30 seconds to type, or 60 seconds when they are in immediate danger. "
    "The player is in immediate danger whenever a hostile creature is alive and close enough to harm them, "
    "or harm to them is marked or under way, even if they are not standing where the harm is shown and even "
    "if they are protected from it for now. Write that many seconds under ### Reaction Window. "
    "When this tick sends the player into the Medusa room ('one_tool_medusa') for the first time, "
    "write 120 seconds instead."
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
    "and remove a mark only when its tile is no longer threatened."
)


def _behaviors(name: str) -> dict:
    data = json.loads((LEVELS / f"{name}.json").read_text(encoding="utf-8"))
    return validate_behaviors_dict(data["Behaviors"])


def test_typing_window_and_bold_sentence_match_in_every_room():
    """The window after a transition is the departing tick's number, so every room carries
    the first-arrival sentence. Later ticks in Medusa do not send the player into the room,
    so they keep the 30 or 60 second rule."""
    for name in ROOMS:
        rules = _behaviors(name)
        assert rules["TypingWindow"] == TYPING_WINDOW
        assert BOLD in rules["TextStyle"]
        assert "do not use **." not in rules["TextStyle"]


def test_medusa_gaze_and_danger_marks():
    rules = _behaviors("one_tool_medusa")
    assert rules["PetrifyingGaze"] == PETRIFYING_GAZE
    assert rules["DangerMark"] == DANGER_MARK
