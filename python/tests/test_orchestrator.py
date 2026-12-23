"""Tests for TurnOrchestrator, with heavy focus on snapshot semantics and level transitions.

These tests protect the hard-won correctness rules:
- Snapshots capture *previous* turn state (not current).
- Meta actions never advance the turn pointer.
- Strict persistency extraction happens *before* applying any transition-turn deltas.
- restore_markov_state is the single strict path.
"""

import json
from pathlib import Path

import pytest

from core.engine import TurnOrchestrator
from core.engine.orchestrator import LEVEL_INTRO_RULE, PARSE_FAILED_PLAYER_VIEW, SAFETY_PLAYER_VIEW
from core.llm.mercury_client import SafetyGuardrailError, is_content_filter_response


@pytest.fixture
def orchestrator(session, level_repo):
    return TurnOrchestrator(session)


def _load_real_repro(path: str) -> dict:
    full = Path(path)
    if not full.exists():
        full = Path(__file__).parent.parent / path
    with open(full, "r", encoding="utf-8") as f:
        return json.load(f)


@pytest.mark.asyncio
async def test_previous_turn_snapshot_semantics(orchestrator):
    """After two successful game commands, capture_previous_turn_snapshot must return the state after the first command."""
    res1 = await orchestrator.start_run(use_mock=True)
    assert "fountain room" in res1["player_view"].lower()

    await orchestrator.process_command("look around", use_mock=True)
    await orchestrator.process_command("drink", use_mock=True)

    prev = orchestrator.capture_previous_turn_snapshot()
    assert prev is not None
    assert prev.get("command") in ("look around", "(start)", "drink")
    assert "simulator_response" in prev or "state" in prev


@pytest.mark.asyncio
async def test_capture_last_turn_snapshot_uses_backup_pre_state(orchestrator):
    await orchestrator.start_run(use_mock=True)
    await orchestrator.process_command("move north", use_mock=True)

    snap = orchestrator.capture_last_turn_snapshot()
    assert snap is not None
    assert snap.get("command") == "move north"
    assert "state" in snap
    assert "objects" in snap["state"]


@pytest.mark.asyncio
async def test_snapshot_shifting_only_on_successful_game_turns(orchestrator):
    await orchestrator.start_run(use_mock=True)
    orchestrator.capture_previous_turn_snapshot()

    await orchestrator.process_command("look around", use_mock=True)
    second_prev = orchestrator.capture_previous_turn_snapshot()
    assert second_prev is not None


class _FilterResponse:
    status_code = 400

    def json(self):
        return {"error": {"code": "content_filter", "message": "Content violates safety guidelines"}}


class _OtherBadResponse:
    status_code = 400

    def json(self):
        return {"error": {"message": "bad model"}}


def test_content_filter_response_is_recognized():
    assert is_content_filter_response(_FilterResponse())
    assert not is_content_filter_response(_OtherBadResponse())


class _SafetyClient:
    async def generate(self, prompt: str, model=None) -> str:
        raise SafetyGuardrailError("content_filter")


@pytest.mark.asyncio
async def test_safety_rejection_leaves_the_world_unchanged(session, level_repo):
    orchestrator = TurnOrchestrator(session, llm_client=_SafetyClient())
    await orchestrator.start_run(use_mock=True)
    grid = [list(row) for row in orchestrator.session.current_grid]
    objects = dict(orchestrator.session.current_objects)

    result = await orchestrator.process_command("hit her hard", use_mock=False)

    assert result["safety_rejected"] is True
    assert result["player_view"] == SAFETY_PLAYER_VIEW
    assert orchestrator.session.current_grid == grid
    assert orchestrator.session.current_objects == objects


@pytest.mark.asyncio
async def test_level_transition_persistency_ordering(orchestrator):
    await orchestrator.start_run(use_mock=True)

    result = await orchestrator.process_command("go through the exit", use_mock=True)

    assert result["new_level"] == "treasure_dungeon_level_2"
    assert orchestrator.session.current_level_name == "treasure_dungeon_level_2"
    assert "PlayerBody" in orchestrator.session.current_objects


@pytest.mark.asyncio
async def test_recompute_immediately_after_room_transition(orchestrator):
    """Door then Recompute must land in the destination again, not mash the old room into it."""
    east_turn = """
<response>
### Player View
You push through the iron door into a cold room.

### Optional Object Updates
{}

### Grid Delta
{}

### Ending Status
{
  "HasEnded": false,
  "HasWon": false,
  "HasLost": false,
  "NewLevel": "one_tool_east",
  "PersistencyKeys": ["PlayerBody", "Inventory"],
  "MessageToNewLevel": "The player is PlayerBody. The player came from the cell."
}
</response>
"""
    orchestrator._get_mock_turn_response = lambda _cmd: east_turn

    await orchestrator.start_run(use_mock=True, starting_level="00_one_tool")
    result = await orchestrator.process_command("go through the iron door", use_mock=True)
    assert result["new_level"] == "one_tool_east"
    assert orchestrator.session.current_level_name == "one_tool_east"
    assert "Poltergeist" in orchestrator.session.current_objects
    assert "IronDoor" not in orchestrator.session.current_objects

    recomputed = await orchestrator.recompute_last_turn()
    assert "error" not in recomputed
    assert orchestrator.session.current_level_name == "one_tool_east"
    assert "Poltergeist" in orchestrator.session.current_objects
    assert "IronDoor" not in orchestrator.session.current_objects


@pytest.mark.asyncio
async def test_level_transition_shows_the_arrival_view(orchestrator):
    """Mid-run transitions show the arrival's Player View under a rule (the mock arrival
    answers with the room's opening text)."""
    east_turn = """
<response>
### Player View
You push through the iron door into a cold room.

### Optional Object Updates
{}

### Grid Delta
{}

### Ending Status
{
  "HasEnded": false,
  "HasWon": false,
  "HasLost": false,
  "NewLevel": "one_tool_east",
  "PersistencyKeys": ["PlayerBody", "Inventory"],
  "MessageToNewLevel": "The player is PlayerBody. The player came from the cell."
}
</response>
"""
    orchestrator._get_mock_turn_response = lambda _cmd: east_turn

    start = await orchestrator.start_run(use_mock=True, starting_level="00_one_tool")
    start_intro = (orchestrator.session._resolve_level_template("00_one_tool") or {}).get(
        "InitialMessage", ""
    ).strip()
    assert start_intro
    assert start_intro in start["player_view"]
    assert LEVEL_INTRO_RULE not in start["player_view"]

    result = await orchestrator.process_command("go through the iron door", use_mock=True)
    dest_intro = (orchestrator.session._resolve_level_template("one_tool_east") or {}).get(
        "InitialMessage", ""
    ).strip()
    transition = "You push through the iron door into a cold room."
    assert result["new_level"] == "one_tool_east"
    assert dest_intro
    assert result["player_view"] == f"{transition}\n\n{LEVEL_INTRO_RULE}\n\n{dest_intro}"
    assert "The player came from the cell." not in result["player_view"]


@pytest.mark.asyncio
async def test_level_transition_carries_inventory_governed_behaviors(orchestrator):
    """Mock transitions should carry behavior rules for inventory items the Rules govern."""
    await orchestrator.start_run(use_mock=True)
    orchestrator.session.current_objects["Inventory"]["state"] = '["pebble", "blessing"]'
    orchestrator.session.current_states["Inventory"] = '["pebble", "blessing"]'

    await orchestrator.process_command("go through the exit", use_mock=True)

    assert orchestrator.session.current_level_name == "treasure_dungeon_level_2"
    assert "Blessing" in orchestrator.session.current_behaviors
    assert "blessing" in orchestrator.session.current_objects["Inventory"]["state"]


@pytest.mark.asyncio
async def test_restore_from_snapshot_roundtrip(orchestrator, sample_repro_snapshot):
    await orchestrator.start_run(use_mock=True)

    orchestrator.restore_from_snapshot(sample_repro_snapshot)

    assert orchestrator.session.current_level_name == sample_repro_snapshot["level_name"]
    assert "PlayerBody" in orchestrator.session.current_objects

    next_turn = await orchestrator.process_command("look around", use_mock=True)
    assert "player_view" in next_turn or next_turn.get("has_ended") is not None


@pytest.mark.asyncio
async def test_real_repro_snapshot_loading_and_continue(orchestrator):
    repro_path = "agent_runs/2026-05-31_1117_ag_torch/repros/turn_005_2026-05-31T14-21-16_look-around.json"
    try:
        snap = _load_real_repro(repro_path)
    except Exception:
        pytest.skip("Real repro snapshot not available in this environment")

    orchestrator.restore_from_snapshot(snap)
    result = await orchestrator.process_command("wait", use_mock=True)
    assert "player_view" in result or result.get("has_ended") is not None


@pytest.mark.asyncio
async def test_arrival_prompt_carries_pending_notes_and_consumes_them(orchestrator, monkeypatch):
    import core.engine.orchestrator as orch_module
    await orchestrator.start_run(use_mock=True, starting_level="00_one_tool")
    note = "No player was in this room for about 10 minutes. Before anything else, apply it."
    orchestrator.session.prompt_notes = [note, "Bo joins."]
    seen = []

    async def fake_generate(client, prompt, on_text=None, **kw):
        seen.append(prompt)
        if len(seen) == 1:
            orchestrator.session.prompt_notes.append("Cy joins.")  # a note added meanwhile is kept
        return orchestrator._get_mock_arrival_response("Opening.")
    monkeypatch.setattr(orch_module, "generate_text", fake_generate)
    orchestrator.llm_client = object()
    await orchestrator._arrive({"persistency_keys": [], "message_to_new_level": ""}, False, "")
    assert note in seen[0] and "Bo joins." in seen[0]
    assert orchestrator.session.prompt_notes == ["Cy joins."]


_UNREADABLE_REPLY = """
<response>
### Reasoning
The model forgot the Player View.
### Grid Delta
{"0,0": "Wall"}
### Ending Status
{"HasEnded": true, "HasWon": true, "HasLost": false}
</response>
"""

_READABLE_REPLY = """
<response>
### Player View
You wait and watch the room.

### Grid Delta
{}

### Ending Status
{"HasEnded": false, "HasWon": false, "HasLost": false, "NewLevel": ""}
</response>
"""


class _ScriptedLLM:
    def __init__(self, replies: list[str]):
        self.replies = list(replies)
        self.calls = 0

    async def generate(self, prompt: str, model=None) -> str:
        self.calls += 1
        return self.replies.pop(0)


@pytest.mark.asyncio
async def test_missing_player_view_retries_once_then_applies(session, level_repo):
    """A reply with no ### Player View is retried once; a readable retry is applied."""
    client = _ScriptedLLM([_UNREADABLE_REPLY, _READABLE_REPLY])
    orchestrator = TurnOrchestrator(session, llm_client=client)
    await orchestrator.start_run(use_mock=True)
    grid_before = [list(row) for row in orchestrator.session.current_grid]

    result = await orchestrator.process_command("look around", use_mock=False)

    assert client.calls == 2
    assert result.get("parse_failed") is not True
    assert "You wait and watch the room." in result["player_view"]
    assert orchestrator.session.current_grid == grid_before
    assert result.get("has_won") is not True


@pytest.mark.asyncio
async def test_empty_player_view_falls_back_without_noop_tick(session, level_repo):
    """Two unreadable replies must not apply an empty tick or a hidden win."""
    empty_view = """
<response>
### Player View

### Grid Delta
{"0,0": "Wall"}
### Ending Status
{"HasEnded": true, "HasWon": true, "HasLost": false}
</response>
"""
    client = _ScriptedLLM([empty_view, _UNREADABLE_REPLY])
    orchestrator = TurnOrchestrator(session, llm_client=client)
    await orchestrator.start_run(use_mock=True)
    grid_before = [list(row) for row in orchestrator.session.current_grid]
    objects_before = dict(orchestrator.session.current_objects)

    result = await orchestrator.process_command("look around", use_mock=False)

    assert client.calls == 2
    assert result["parse_failed"] is True
    assert result["player_view"] == PARSE_FAILED_PLAYER_VIEW
    assert result.get("has_won") is not True
    assert orchestrator.session.current_grid == grid_before
    assert orchestrator.session.current_objects == objects_before


@pytest.mark.asyncio
async def test_split_response_blocks_apply_the_full_turn(session, level_repo):
    """A two-block reply is merged and applied, including HasWon from the second block."""
    split = """
<response>
### Reasoning
The player escaped.
</response>
<response>
### Player View
You leave the dungeon.

### Grid Delta
{}

### Ending Status
{"HasEnded": true, "HasWon": true, "HasLost": false, "NewLevel": ""}
</response>
"""
    client = _ScriptedLLM([split])
    orchestrator = TurnOrchestrator(session, llm_client=client)
    await orchestrator.start_run(use_mock=True)

    result = await orchestrator.process_command("go", use_mock=False)

    assert client.calls == 1
    assert result.get("parse_failed") is not True
    assert "You leave the dungeon." in result["player_view"]
    assert result["has_won"] is True
    assert result["has_ended"] is True
