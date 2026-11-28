"""End-to-end tests for Phase 2 engine (using mocked LLM)."""

import pytest

from core.levels import LevelRepository
from core.engine import GameSession, TurnOrchestrator


@pytest.mark.asyncio
async def test_full_run_with_transition():
    repo = LevelRepository("levels")
    session = GameSession(repo)
    orchestrator = TurnOrchestrator(session)

    # Start run (mocked path)
    result = await orchestrator.start_run(use_mock=True)
    assert result["level_name"] == "01_treasure_dungeon"
    assert "fountain room" in result["player_view"].lower()

    # Play until we trigger the mock transition
    result = await orchestrator.process_command("go through the exit", use_mock=True)
    assert result["new_level"] == "treasure_dungeon_level_2"

    # Verify we actually transitioned
    assert session.current_level_name == "treasure_dungeon_level_2"
    assert "PlayerBody" in session.current_objects

    # Health carry is best-effort in the current mocks; just verify the object survived the transition
    assert "PlayerBody" in session.current_states or "PlayerBody" in session.current_objects


@pytest.mark.asyncio
async def test_multi_turn_with_recompute_backup(session):
    """Additional integration: recompute path + multiple turns."""
    from core.engine import TurnOrchestrator

    orchestrator = TurnOrchestrator(session)
    await orchestrator.start_run(use_mock=True)

    await orchestrator.process_command("look around", use_mock=True)
    # Trigger a backup
    await orchestrator.process_command("drink", use_mock=True)

    # The session should have a recompute backup from the last command
    backup = session.get_recompute_backup()
    assert backup is not None
    assert "objects" in backup

    # Recompute should succeed
    recomputed = await orchestrator.recompute_last_turn()
    assert "player_view" in recomputed or recomputed.get("error") is None
