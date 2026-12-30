"""Unit tests for the opt-in world-tick budget prototype."""

import json
from pathlib import Path

from core.engine.tick_chain import (
    DEFAULT_TICK_BUDGET_MIN_TICKS,
    compute_tick_budget,
    live_clock,
    next_budget_wait_ms,
    tick_budget_enabled,
    tick_budget_min_ticks,
)
from core.parser.response_parser import ResponseParser
from core.prompts.prompt_builder import (
    CHAIN_TICK_INSTRUCTION,
    TICK_BUDGET_INSTRUCTION,
    build_turn_prompt_v2,
)


def test_tick_budget_level_helpers():
    assert not tick_budget_enabled(None)
    assert not tick_budget_enabled({})
    assert not tick_budget_enabled({"TickBudget": {"enabled": False}})
    assert tick_budget_enabled({"TickBudget": True})
    assert tick_budget_enabled({"TickBudget": {"min_ticks": 4}})
    assert tick_budget_min_ticks({"TickBudget": True}) == DEFAULT_TICK_BUDGET_MIN_TICKS
    assert tick_budget_min_ticks({"TickBudget": {"min_ticks": 5}}) == 5
    assert tick_budget_min_ticks({"TickBudget": {"min_ticks": 0}}) == 1


def test_compute_tick_budget_no_upper_cap():
    assert compute_tick_budget(0.5, 3) == 3
    assert compute_tick_budget(2.9, 3) == 3
    assert compute_tick_budget(12.4, 3) == 12
    assert compute_tick_budget(600.8, 3) == 600


def test_next_budget_wait_ms():
    assert next_budget_wait_ms(2, 3) == 2000
    assert next_budget_wait_ms(5, 3) == 5000
    assert next_budget_wait_ms(None, 3) == 3000
    assert next_budget_wait_ms(0, 3) == 3000


def test_build_turn_prompt_v2_tick_budget():
    level_data = {
        "objects": {"PlayerBody": {"state": "ControlledBy Player; health 10/10"}},
        "grid": [["Floor;PlayerBody"]],
        "behaviors": json.dumps({"ActionDurations": "1 tick = 1s."}),
    }
    prompt = build_turn_prompt_v2(level_data, "walk north and open door", chain=True, tick_budget=12)
    assert "- Tick Budget: 12" in prompt
    assert TICK_BUDGET_INSTRUCTION in prompt
    assert "### Next Actions" in prompt
    assert "### Next Step Ticks" in prompt
    assert CHAIN_TICK_INSTRUCTION not in prompt
    assert "### Reaction Window" not in prompt

    normal = build_turn_prompt_v2(level_data, "walk north", chain=True)
    assert "- Tick Budget:" not in normal
    assert CHAIN_TICK_INSTRUCTION in normal
    assert "### Reaction Window" in normal


def test_parse_next_step_ticks():
    parser = ResponseParser()
    reply = """<response>
### Player View
You start prying the iron door.

### Optional Object Updates
{}

### Grid Delta
{}

### Ending Status
{"HasEnded": false, "HasWon": false, "HasLost": false, "NewLevel": "", "MessageToNewLevel": "", "PersistencyKeys": []}

### Next Actions
finish prying the iron door open

### Next Step Ticks
2
</response>"""
    sections = parser.parse_response_sections(reply)
    assert sections["next_actions"] == "finish prying the iron door open"
    assert sections["next_step_ticks"] == 2

    empty_reply = reply.replace("finish prying the iron door open", "").replace("\n2\n", "\nnone\n")
    sections2 = parser.parse_response_sections(empty_reply)
    assert sections2["next_actions"] == ""
    assert sections2["next_step_ticks"] is None


def test_one_tool_levels_opt_in_and_others_unchanged():
    levels_dir = Path(__file__).resolve().parent.parent / "levels"
    for name in ("00_one_tool.json", "one_tool_east.json", "one_tool_west.json", "one_tool_medusa.json", "one_tool_exit.json"):
        data = json.loads((levels_dir / name).read_text(encoding="utf-8"))
        assert tick_budget_enabled(data), name
        assert not live_clock(data), name
        assert tick_budget_min_ticks(data) == 3, name
        assert "ActionDurations" in data["Behaviors"], name
        assert "IdleAndWaiting" in data["Behaviors"], name
        assert "TypingWindow" not in data["Behaviors"], name

    oakhaven = json.loads((levels_dir / "10_oakhaven_square.json").read_text(encoding="utf-8"))
    assert not tick_budget_enabled(oakhaven)
