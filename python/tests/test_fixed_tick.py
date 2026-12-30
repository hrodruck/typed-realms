import json
from pathlib import Path

from core.engine.tick_chain import (
    FIXED_TICK_MS,
    fixed_tick,
    fixed_tick_ms,
    grid_wait_s,
    next_grid_boundary,
)
from core.prompts.prompt_builder import build_turn_prompt_v2

LEVELS = Path(__file__).resolve().parents[1] / "levels"
ONE_TOOL = ["00_one_tool", "one_tool_east", "one_tool_west", "one_tool_medusa", "one_tool_exit"]


def test_fixed_tick_flag_and_config():
    assert FIXED_TICK_MS == 3_000
    assert fixed_tick({"FixedTick": True})
    assert fixed_tick({"FixedTick": {"seconds": 3}})
    assert not fixed_tick({"FixedTick": {"enabled": False}})
    assert not fixed_tick({"LiveClock": True})
    assert not fixed_tick(None)
    assert fixed_tick_ms({"FixedTick": {"seconds": 6}}) == 6_000
    assert fixed_tick_ms({"FixedTick": True}) == 3_000
    for stem in ONE_TOOL:
        data = json.loads((LEVELS / f"{stem}.json").read_text())
        assert fixed_tick(data)
        assert data["FixedTick"]["calm_actions"] == 5 and data["FixedTick"]["danger_actions"] == 1
        assert data["LLM"]["reasoning_effort"] == "low"
        assert data["TickArrival"]["reasoning_effort"] == "medium"
    for path in LEVELS.glob("*.json"):
        if path.stem not in ONE_TOOL and "archive" not in path.parts:
            try:
                data = json.loads(path.read_text())
            except ValueError:
                continue
            assert not (isinstance(data, dict) and data.get("FixedTick")), path.name


def test_grid_boundaries_are_epoch_aligned():
    assert next_grid_boundary(0.0) == 3.0
    assert next_grid_boundary(3.0) == 6.0
    assert next_grid_boundary(4.2) == 6.0
    assert abs(grid_wait_s(4.2) - 1.8) < 1e-6
    # A chain tick arriving just after a boundary starts at once.
    assert grid_wait_s(6.1, grace_s=0.25) == 0.0
    assert abs(grid_wait_s(6.5, grace_s=0.25) - 2.5) < 1e-6
    # Landing: a result ready at 6.0 lands at 6.0; a late one waits for 9.0.
    assert abs(grid_wait_s(5.99) - 0.01) < 1e-6
    assert abs(grid_wait_s(6.4) - 2.6) < 1e-6


def test_fixed_tick_prompt_replaces_one_action_rule():
    data = {"objects": {"PlayerBody": {}}, "grid": [], "behaviors": "{}"}
    plain = build_turn_prompt_v2(data, "look", chain=True)
    fixed = build_turn_prompt_v2(data, "look", chain=True, fixed_tick=True)
    assert "a tick is exactly one action" in plain
    assert "a tick is exactly one action" not in fixed
    assert "one fixed tick of 3 seconds" in fixed
    assert "### Next Actions" in fixed
    cut = plain.index("- RandomData:")
    assert plain[:cut] == fixed[:cut]
