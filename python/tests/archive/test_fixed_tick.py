import json
from pathlib import Path

from core.api.multiplayer import multiplayer_rules
from core.engine.tick_chain import (
    FIXED_TICK_MS,
    FIXED_TICK_WAIT,
    LIVE_CLOCK_WAIT,
    fixed_tick,
    fixed_tick_ms,
    grid_wait_s,
    live_clock_wait,
    next_grid_boundary,
)
from core.levels.dungeon import dungeon_entrypoints
from core.prompts.prompt_builder import build_turn_prompt_v2

LEVELS = Path(__file__).resolve().parents[1] / "levels"
ONE_TOOL_2 = [
    "11_one_tool_2",
    "one_tool_2_east",
    "one_tool_2_west",
    "one_tool_2_medusa",
    "one_tool_2_exit",
]


def test_fixed_tick_flag_and_config():
    assert FIXED_TICK_MS == 3_000
    assert fixed_tick({"FixedTick": True})
    assert fixed_tick({"FixedTick": {"seconds": 3}})
    assert not fixed_tick({"FixedTick": {"enabled": False}})
    assert not fixed_tick({"LiveClock": True})
    assert not fixed_tick(None)
    assert fixed_tick_ms({"FixedTick": {"seconds": 6}}) == 6_000
    assert fixed_tick_ms({"FixedTick": True}) == 3_000
    assert live_clock_wait({"FixedTick": True}) == FIXED_TICK_WAIT
    assert live_clock_wait({"LiveClock": True}) == LIVE_CLOCK_WAIT

    raw_levels = {}
    for path in LEVELS.glob("*.json"):
        if "archive" in path.parts:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if isinstance(data, dict):
            raw_levels[path.stem] = data
            if path.stem in ONE_TOOL_2:
                assert fixed_tick(data), path.name
                assert data["FixedTick"] == {"seconds": 3, "calm_actions": 5, "danger_actions": 1}
                assert data["LLM"]["reasoning_effort"] == "low"
                assert data["TickArrival"]["reasoning_effort"] == "medium"
                assert "TypingWindow" not in data["Behaviors"]
                assert data["Behaviors"]["ActionValidity"].endswith("Pending wind-ups still count down.")
                for k in ("Aggression", "WindUps", "Stances"):
                    assert k in data["Behaviors"], (path.name, k)
            else:
                assert not fixed_tick(data), path.name

    # Shared realm-level prefix identical across all five One Tool 2 rooms
    ref_items = list(raw_levels["11_one_tool_2"]["Behaviors"].items())[:25]
    for stem in ONE_TOOL_2:
        assert list(raw_levels[stem]["Behaviors"].items())[:25] == ref_items
        assert dungeon_entrypoints(stem, raw_levels) == ["11_one_tool_2"]
        assert bool(raw_levels[stem].get("Entrypoint")) == (stem == "11_one_tool_2")


def test_grid_boundaries_are_epoch_aligned():
    assert next_grid_boundary(0.0) == 3.0
    assert next_grid_boundary(3.0) == 6.0
    assert next_grid_boundary(4.2) == 6.0
    assert abs(grid_wait_s(4.2) - 1.8) < 1e-6
    assert grid_wait_s(6.1, grace_s=0.25) == 0.0
    assert abs(grid_wait_s(6.5, grace_s=0.25) - 2.5) < 1e-6
    assert abs(grid_wait_s(5.99) - 0.01) < 1e-6
    assert abs(grid_wait_s(6.4) - 2.6) < 1e-6


def test_fixed_tick_prompt_and_multiplayer_wait():
    data = {"objects": {"PlayerBody": {}}, "grid": [], "behaviors": "{}"}
    plain = build_turn_prompt_v2(data, "look", chain=True)
    fixed = build_turn_prompt_v2(data, "look", chain=True, fixed_tick=True)
    assert "a tick is exactly one action" in plain
    assert "a tick is exactly one action" not in fixed
    assert "one fixed tick of 3 seconds" in fixed
    assert "move toward it first" in fixed
    assert "### Next Actions" in fixed
    cut = plain.index("- RandomData:")
    assert plain[:cut] == fixed[:cut]

    players = [{"name": "Ana", "body": "PlayerBody", "inventory": "Inventory"}]
    assert "holds still" in multiplayer_rules(players, fixed_tick=False)
    assert "takes no new action" in multiplayer_rules(players, fixed_tick=True)
