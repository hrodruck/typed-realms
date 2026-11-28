"""Lightweight unit tests for testable pieces of the Grok file agent client harness.

Focus is on pure or near-pure helpers that don't require the full polling loop,
bridge, or live Grok session. These improve coverage on core/headless/ without
heavy integration infrastructure.
"""

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.headless.agent_client import BaseAgentClient
from core.headless.agent_tester import AgentTester
from core.headless.grok_file_agent_client import (
    _safe_print,
    _append_transcript_entry,
    _append_play_log,
    _write_turn_status,
    _write_initial_rich_context,
)


def test_safe_print_does_not_crash_on_unicode():
    """_safe_print should swallow UnicodeEncodeError on Windows consoles."""
    # This should never raise, even with fancy characters
    _safe_print("Test with fancy dash \u2011 and ≥ symbols", flush=True)
    _safe_print("Plain text is fine too")


def test_append_transcript_entry_creates_and_appends(tmp_path: Path):
    transcript_path = tmp_path / "transcript.jsonl"

    entry1 = {"turn": 1, "command": "look", "player_view": "You look."}
    _append_transcript_entry(tmp_path, entry1)

    assert transcript_path.exists()
    lines = transcript_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["command"] == "look"

    # Append a second entry
    entry2 = {"turn": 2, "command": "drink"}
    _append_transcript_entry(tmp_path, entry2)

    lines = transcript_path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["command"] == "drink"


def test_write_turn_status_writes_json(tmp_path: Path):
    """_write_turn_status takes explicit fields (not a dict)."""
    status_path = tmp_path / "current_turn_status.json"

    _write_turn_status(
        run_dir=tmp_path,
        turn=7,
        goal_index=0,
        phase="awaiting_brain",
        command="go north",
    )

    assert status_path.exists()
    data = json.loads(status_path.read_text(encoding="utf-8"))
    assert data["turn"] == 7
    assert data["command"] == "go north"
    assert data["phase"] == "awaiting_brain"


def test_write_initial_rich_context(tmp_path: Path):
    """Minimal valid call for the initial context writer."""
    ctx_path = tmp_path / "latest_context.json"

    # We only need something with the attributes the function reads
    class DummyOrch:
        _last_prompt_sent = "initial prompt"
        _last_response_text = "initial response"

    start_result = {
        "player_view": "You arrive in the fountain room.",
        "current_level": "01_treasure_dungeon",
    }

    _write_initial_rich_context(
        run_dir=tmp_path,
        start_result=start_result,
        goals=["Explore the fountain", "Find the exit"],
        current_goal_index=0,
        orchestrator=DummyOrch(),
    )

    assert ctx_path.exists()
    data = json.loads(ctx_path.read_text(encoding="utf-8"))
    assert "goals" in data
    assert data["is_initial"] is True
    assert "timestamp" in data


def test_append_play_log_creates_and_appends_human_readable(tmp_path: Path):
    """_append_play_log produces a clean text file with commands + views for humans."""
    log_path = tmp_path / "play_log.txt"

    _append_play_log(tmp_path, "=== GAME START (goal 0) ===\nYou stand before the fountain.\n")
    _append_play_log(tmp_path,
        "--- Turn 001 | goal 0 ---\n"
        "COMMAND: approach the fountain\n"
        "You step closer. The water glows softly.\n")

    assert log_path.exists()
    content = log_path.read_text(encoding="utf-8")
    assert "GAME START" in content
    assert "COMMAND: approach the fountain" in content
    assert "You step closer" in content

    # Append a recompute-style entry and a footer
    _append_play_log(tmp_path,
        "--- Turn 002 | RECOMPUTE | goal 0 ---\n"
        "COMMAND: drink from the fountain\n"
        "(recomputed view here)\n")
    _append_play_log(tmp_path, "\n=== RUN FINISHED ===\nTurns played: 2\nFinal goal index: 1\n")

    content = log_path.read_text(encoding="utf-8")
    assert "RECOMPUTE" in content
    assert "RUN FINISHED" in content
    # Should contain multiple blocks
    assert content.count("--- Turn") >= 2


class _JumpyClient(BaseAgentClient):
    """Fake brain that tries to jump goals forward (and sometimes back) to test harness clamp."""
    def __init__(self, jump_to: int = 99):
        self.jump_to = jump_to
        self.call_count = 0

    async def decide_next_action(self, *a, **k):
        self.call_count += 1
        # Always propose a big jump (never a legitimate +1). Harness must ignore it.
        return {
            "command": f"do something {self.call_count}",
            "reasoning": "testing jump",
            "goal_index": self.jump_to,
        }


@pytest.mark.asyncio
async def test_agent_tester_enforces_one_goal_at_a_time(tmp_path: Path, capsys):
    """
    The harness (AgentTester) used by ai_player must advance current_goal_index
    by at most +1 per turn even when the brain returns wildly high (or low) goal_index.
    This is the core fix for "jumping from one goal to next/previous goals incorrectly".
    """
    goals = ["G0", "G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9", "G10"]

    # Minimal stubs so run() can execute a few turns without real simulator/LLM.
    mock_session = MagicMock()
    mock_session.current_level_name = "test_level"

    mock_orch = MagicMock()
    mock_orch.start_run = AsyncMock(return_value={"player_view": "start", "has_ended": False})
    # Return a result that never ends the game; run() will stop at max_turns.
    mock_orch.process_command = AsyncMock(return_value={"player_view": "ok", "has_ended": False, "new_level": None})

    client = _JumpyClient(jump_to=99)  # always tries to claim "goal 99"

    tester = AgentTester(
        session=mock_session,
        orchestrator=mock_orch,
        agent_client=client,
        goals=goals,
    )

    # Drive a short run. Client always proposes 99 (big jump). The +0/+1 clamp in AgentTester
    # must completely ignore it; we must stay at 0 for all 5 turns.
    report = await tester.run(max_turns=5)

    assert tester.current_goal_index == 0, f"Clamp failed: jumped to {tester.current_goal_index} (should have stayed at 0)"
    # The final_goal_index in report must match the clamped value (0).
    assert report["final_goal_index"] == 0
    # From the captured output we also see it printed "Pursuing goal #0: G0" for every turn (0-based as requested).

    # Transcript should only ever record the effective (clamped) index, i.e. 0 (or None for start).
    gis_in_transcript = [e.get("goal_index") for e in tester.transcript if e.get("goal_index") is not None]
    assert all(gi == 0 for gi in gis_in_transcript if isinstance(gi, int)), f"Transcript had non-clamped gis: {gis_in_transcript}"

    # Verify console output from harness (AgentTester, used by ai_player) is now 0-based for turns and goals.
    captured = capsys.readouterr()
    out = captured.out
    assert "Starting goal #0:" in out, "Expected 0-based starting goal print"
    assert "[Turn 0] Pursuing goal #0:" in out, "Expected 0-based turn and goal in pursuing print"
    assert "Final goal index: 0 (0-based)" in out, "Expected 0-based final index print (no +1)"
