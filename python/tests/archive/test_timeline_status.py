import json
from pathlib import Path
from types import SimpleNamespace

from core.engine.timeline_runner import TimelineSessionRunner
from core.prompts.timeline_prompt import parse_timeline_response


def test_closing_status_persists_under_narration_and_commands():
    level = json.loads((Path(__file__).resolve().parents[1] / "levels" / "12_timeline.json").read_text())
    repo = SimpleNamespace(
        get_level=lambda n: level if n == "12_timeline" else None,
        list_levels=lambda: ["12_timeline"],
    )
    r = TimelineSessionRunner(
        "timeline-status",
        {"orchestrator": SimpleNamespace(session=SimpleNamespace(level_repo=repo))},
        "12_timeline",
        use_mock=True,
    )
    first = "Health: You 15/15\nYour inventory now has: empty"
    second = "Health: You 14/15\nYour inventory now has: rope"
    events, _, err = parse_timeline_response(json.dumps({"events": [
        {"at": 1, "actor": "World", "narration": "", "closing_status": first},
        {"at": 2, "actor": "Rat", "narration": "The rat moves."},
        {"at": 3, "actor": "World", "narration": "", "closing_status": second},
        {"at": 4, "actor": "World", "narration": "", "perceivers": ["Rat"], "closing_status": "hidden"},
    ]}))
    assert err is None
    room = r.current_room()
    room.schedule = events
    room.prefilled = True
    room.horizon_until = 30

    # The projection for a future call includes scheduled status changes.
    r.enqueue_player_command("look around")
    ctx = r.world.start_call("12_timeline", "reacting")
    assert ctx.closing_status == second
    room.in_flight = None

    r.world.advance_to(0.5)
    assert r.world.closing_status == ""
    r.world.advance_to(1)
    assert r.displayed_narrative().endswith("\n\n" + first)
    r.world.advance_to(2)
    r.enqueue_player_command("look around")
    assert r.displayed_narrative() == "[i]> look around[/i]\n\n" + first
    r.world.advance_to(4)
    assert r.displayed_narrative() == "[i]> look around[/i]\n\n" + second
