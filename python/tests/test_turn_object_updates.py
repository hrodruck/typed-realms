"""A turn's Optional Object Updates reach the live session and the level editor's snapshot.

Repro of the 'pet the sheep' report: the narrator returned a valid Optional Object Updates
block and an empty Grid Delta {}. The empty delta must not drop the object updates.
"""

from pathlib import Path

import pytest

from core.engine import TurnOrchestrator
from core.parser.response_parser import ResponseParser
from core.assistant.quota import daily_limit_from_env

REPLY = (Path(__file__).parent / "data" / "sheep_pet_reply.txt").read_text(encoding="utf-8")
NEW_STATE = "happy, nuzzling the player's hand, eyes half-closed"
NEW_LOOKS = "large fluffy white sheep with a dark face, leaning forward with eyes half-closed in contentment"


class _FakeLLM:
    async def generate(self, prompt: str, **_kw) -> str:
        return REPLY


def test_parser_reads_object_updates_with_empty_grid_delta():
    sections = ResponseParser().parse_response_sections(REPLY)
    assert sections["grid_delta"] == {}
    assert sections["object_updates"]["Sheep"]["state"] == NEW_STATE


@pytest.mark.asyncio
async def test_turn_updates_reach_level_editor_snapshot(session):
    orch = TurnOrchestrator(session)
    await orch.start_run(use_mock=True)
    session.current_objects["Sheep"] = {
        "z_index": 150, "in_grid": True, "state": "content, grazing",
        "sprite_description": "large fluffy white sheep grazing",
    }
    grid_before = [list(r) for r in session.current_grid]
    orch.llm_client = _FakeLLM()
    await orch.process_command("pet the sheep")
    snap = session.get_level_editor_snapshot()
    assert snap["Objects"]["Sheep"]["state"] == NEW_STATE
    assert snap["Objects"]["Sheep"]["sprite_description"] == NEW_LOOKS
    assert session.current_states["Sheep"] == NEW_STATE
    assert snap["Grid"] == grid_before


def test_decimal_comma_env_number(monkeypatch):
    monkeypatch.setenv("SPRITE_PREVIEW_COST_USD", "0,003")
    assert daily_limit_from_env("SPRITE_PREVIEW_COST_USD", 0.07) == pytest.approx(0.003)
    monkeypatch.setenv("SPRITE_PREVIEW_COST_USD", "1,000.5")
    assert daily_limit_from_env("SPRITE_PREVIEW_COST_USD", 0.07) == 0.07
