"""Behavior DAG compiler, linter, selector, prompt layout, and logging.

All LLM calls are mocked. CI must not need API keys.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from core.behavior_dag.cache import clear_compile_cache, lookup
from core.behavior_dag.compile import compile_now, lookup_compiled, schedule_compile
from core.behavior_dag.config import ENGINE_ALWAYS_ON, enabled
from core.behavior_dag.dag import expand_causal, find_cycles, topological_order
from core.behavior_dag.hashutil import behaviors_sha256
from core.behavior_dag.linter import lint_compiled
from core.behavior_dag.log import COMMON_FIELDS, usage_fields
from core.behavior_dag.runtime import classify_rules, prepare_turn, split_for_prompt
from core.llm.usage import LLMResult, LLMUsage
from core.prompts.prompt_builder import build_turn_prompt_v2
from tests.test_helpers import load_v2_level


DRAGON = "02_dont_wake_the_dragon"


class FakeClient:
    provider = "fake"
    default_model = "fake-model"
    thinking = False
    reasoning_effort = "low"

    def __init__(self, reply: str, usage: LLMUsage | None = None):
        self.reply = reply
        self.usage = usage or LLMUsage(
            model="celeris-1-magnus",
            input_tokens=100,
            output_tokens=40,
            reasoning_tokens=10,
            cached_tokens=5,
        )
        self.calls = 0
        self.prompts: list[str] = []

    async def generate_with_usage(self, prompt, model=None):
        self.calls += 1
        self.prompts.append(prompt)
        return LLMResult(text=self.reply, usage=self.usage)

    async def generate(self, prompt, model=None):
        result = await self.generate_with_usage(prompt, model=model)
        return result.text

    async def close(self):
        return None


class BoomClient(FakeClient):
    async def generate_with_usage(self, prompt, model=None):
        self.calls += 1
        raise TimeoutError("selector timed out")


def _compiler_reply(behaviors: dict[str, str], *, extra_edges=None, writes=None) -> str:
    rules = {}
    for key, text in behaviors.items():
        rules[key] = {
            "header": f"when {key} matters",
            "always_on": key in ENGINE_ALWAYS_ON or key in {"Movement", "Inventory"},
            "reads": [f"{key}: state"],
            "writes": list((writes or {}).get(key, [])),
        }
    edges = extra_edges or []
    return json.dumps({"rules": rules, "causal_edges": edges})


@pytest.fixture
def dag_env(monkeypatch, tmp_path):
    monkeypatch.setenv("BEHAVIOR_DAG", "on")
    monkeypatch.setenv("BEHAVIOR_DAG_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("BEHAVIOR_DAG_LOG_PATH", str(tmp_path / "dag.jsonl"))
    clear_compile_cache()
    yield tmp_path
    clear_compile_cache()


def _log_rows(tmp_path: Path) -> list[dict]:
    path = tmp_path / "dag.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_flag_off_by_default(monkeypatch):
    monkeypatch.delenv("BEHAVIOR_DAG", raising=False)
    assert enabled() is False


def test_default_prompt_layout_unchanged_when_flag_off(monkeypatch):
    monkeypatch.delenv("BEHAVIOR_DAG", raising=False)
    level_data = {
        "objects": {"PlayerBody": {"z_index": 500, "in_grid": True, "state": "ok", "sprite_description": "hero"}},
        "grid": [["Floor"] * 10 for _ in range(10)],
        "behaviors": {"Movement": "Move one tile.", "ActionValidity": "Allow plausible actions."},
    }
    with patch("core.prompts.prompt_builder.generate_random_array", return_value=[1] * 10):
        plain = build_turn_prompt_v2(level_data, "look")
        same = build_turn_prompt_v2(level_data, "look", prefix_behaviors=None, suffix_behaviors=None)
    assert plain == same
    assert "- Conditional Rules:" not in plain
    assert plain.index("- Rules:") < plain.index("\n- Object Names:")


@pytest.mark.asyncio
async def test_compiler_hash_cache_and_engine_always_on(dag_env):
    behaviors = {
        "ActionValidity": "Allow plausible actions.",
        "DragonSleep": "The dragon is asleep. Noise wakes it.",
        "General": "Specific beats general.",
    }
    client = FakeClient(_compiler_reply(behaviors))
    first = await compile_now(behaviors, {"Dragon": {}}, client=client, level_name=DRAGON, trigger="load")
    assert client.calls == 1
    assert first["rules"]["ActionValidity"]["always_on"] is True
    assert first["rules"]["General"]["always_on"] is True
    digest = behaviors_sha256(behaviors)
    assert lookup(digest) is not None
    second = await compile_now(behaviors, {"Dragon": {}}, client=client, level_name=DRAGON, trigger="load")
    assert client.calls == 1
    assert second["_metrics"]["cache_hit"] is True
    assert first["_metrics"]["cache_hit"] is False
    rows = _log_rows(dag_env)
    assert rows[0]["event"] == "compile"
    for field in COMMON_FIELDS:
        assert field in rows[0]
    assert rows[0]["cost_usd"] is not None
    assert rows[0]["cost_source"] == "price_table"
    assert rows[0]["input_tokens"] == 100
    assert rows[1]["cache_hit"] is True
    assert rows[1]["cost_source"] == "cache"
    assert rows[1]["latency_ms"] >= 0


@pytest.mark.asyncio
async def test_compiler_forces_always_on_even_if_model_says_false(dag_env):
    behaviors = {"Routing": "Escalate uncertain ticks.", "Nose": "Tickling the nose."}
    reply = {
        "rules": {
            "Routing": {"header": "routing", "always_on": False, "reads": [], "writes": []},
            "Nose": {"header": "tile the dragon is facing", "always_on": False, "reads": [], "writes": []},
        },
        "causal_edges": [],
    }
    artifact = await compile_now(behaviors, {}, client=FakeClient(json.dumps(reply)))
    assert artifact["rules"]["Routing"]["always_on"] is True
    assert artifact["rules"]["Nose"]["always_on"] is False


def test_linter_multi_writer_cycle_blast_and_dead_rule():
    behaviors = {
        "DragonSleep": "Write sleep.",
        "Nose": "Deep sleep.",
        "Sheep": "Bring sheep.",
        "HiddenStaysHidden": "Hidden objects stay hidden.",
        "A": "a",
        "B": "b",
        "C": "c",
        "D": "d",
        "E": "e",
        "F": "f",
        "G": "g",
        "H": "h",
        "I": "i",
    }
    compiled = {
        "rules": {
            "DragonSleep": {"writes": ["Dragon: current sleep state"], "always_on": False},
            "Nose": {"writes": ["Dragon: current sleep state"], "always_on": False},
            "Sheep": {"writes": [], "always_on": False},
            "HiddenStaysHidden": {"writes": [], "always_on": True},
            "A": {"writes": [], "always_on": False},
        },
        "causal_edges": [
            {"from": "Sheep", "to": "Nose", "why": "meal"},
            {"from": "Nose", "to": "DragonSleep", "why": "sleep"},
            {"from": "DragonSleep", "to": "Sheep", "why": "cycle"},
            {"from": "A", "to": "B", "why": ""},
            {"from": "A", "to": "C", "why": ""},
            {"from": "A", "to": "D", "why": ""},
            {"from": "A", "to": "E", "why": ""},
            {"from": "A", "to": "F", "why": ""},
            {"from": "A", "to": "G", "why": ""},
            {"from": "A", "to": "H", "why": ""},
            {"from": "A", "to": "I", "why": ""},
        ],
    }
    objects = load_v2_level(DRAGON)["objects"]
    warnings = lint_compiled(compiled, behaviors, objects)
    kinds = {item["kind"] for item in warnings}
    assert "multi_writer" in kinds
    assert "causal_cycle" in kinds
    assert "blast_radius" in kinds
    assert "dead_rule" in kinds
    assert any(item.get("rule") == "HiddenStaysHidden" for item in warnings)


def test_dag_closure_and_topo_order_and_cycle_fallback():
    edges = [
        {"from": "Sheep", "to": "Nose", "why": "meal"},
        {"from": "Nose", "to": "DragonSleep", "why": "deep sleep"},
    ]
    assert expand_causal(["Sheep"], edges) == ["Sheep", "Nose", "DragonSleep"]
    order = topological_order(
        ["DragonSleep", "Sheep", "Nose"],
        edges,
        ["Sheep", "Nose", "DragonSleep", "Talking"],
    )
    assert order == ["Sheep", "Nose", "DragonSleep"]
    cyclic = edges + [{"from": "DragonSleep", "to": "Sheep", "why": "cycle"}]
    assert find_cycles(cyclic)
    fallback = topological_order(["Sheep", "Nose", "DragonSleep"], cyclic, ["Nose", "Sheep", "DragonSleep"])
    assert fallback == ["Nose", "Sheep", "DragonSleep"]


@pytest.mark.asyncio
async def test_prompt_split_keeps_cache_breakpoint(dag_env):
    behaviors = {
        "ActionValidity": "Allow.",
        "DragonSleep": "Sleep.",
        "Nose": "Nose.",
        "General": "General.",
    }
    compiled = {
        "rules": {
            "ActionValidity": {"header": "validity", "always_on": True, "text_sha256": ""},
            "General": {"header": "general", "always_on": True},
            "DragonSleep": {"header": "dragon sleep", "always_on": False},
            "Nose": {"header": "tile the dragon is facing", "always_on": False},
        },
        "rule_hashes": {},
        "causal_edges": [{"from": "Nose", "to": "DragonSleep", "why": "wake"}],
    }
    from core.behavior_dag.hashutil import rule_hashes
    compiled["rule_hashes"] = rule_hashes(behaviors)
    for key in behaviors:
        compiled["rules"][key]["text_sha256"] = compiled["rule_hashes"][key]
    plan = split_for_prompt(behaviors, compiled, ["Nose"])
    assert "ActionValidity" in plan.prefix
    assert "Nose" in plan.suffix and "DragonSleep" in plan.suffix
    assert list(plan.suffix) == ["Nose", "DragonSleep"]
    level_data = {
        "objects": {"Dragon": {"state": "asleep"}},
        "grid": [["Floor"] * 10 for _ in range(10)],
        "behaviors": behaviors,
    }
    with patch("core.prompts.prompt_builder.generate_random_array", return_value=[1] * 10):
        prompt = build_turn_prompt_v2(
            level_data, "tickle the nose",
            prefix_behaviors=plan.prefix, suffix_behaviors=plan.suffix,
        )
    cut = prompt.index("\n- Object Names:")
    assert "ActionValidity" in prompt[:cut]
    assert "DragonSleep" not in prompt[:cut]
    assert "- Conditional Rules:" in prompt[cut:]
    assert prompt.index("- Conditional Rules:") < prompt.index("- Command:")
    assert prompt.index("\n- Object Names:") < prompt.index("- Conditional Rules:")


@pytest.mark.asyncio
async def test_live_edit_and_persistency_uncompiled_stay_in_prefix(dag_env):
    behaviors = {"ActionValidity": "Allow.", "Blessing": "The fountain blesses the drinker."}
    compiled = {
        "rules": {"ActionValidity": {"header": "validity", "always_on": True}},
        "rule_hashes": {},
        "causal_edges": [],
    }
    from core.behavior_dag.hashutil import rule_hashes
    compiled["rule_hashes"] = rule_hashes({"ActionValidity": "Allow."})
    prefix, conditional, uncompiled = classify_rules(behaviors, compiled)
    assert "Blessing" in prefix and "Blessing" in uncompiled
    edited = {"ActionValidity": "Allow, but stricter.", "DragonSleep": "Sleep."}
    compiled2 = {
        "rules": {
            "ActionValidity": {"header": "validity", "always_on": True},
            "DragonSleep": {"header": "sleep", "always_on": False},
        },
        "rule_hashes": rule_hashes({"ActionValidity": "Allow.", "DragonSleep": "Sleep."}),
        "causal_edges": [],
    }
    prefix2, conditional2, uncompiled2 = classify_rules(edited, compiled2)
    assert "ActionValidity" in uncompiled2 and "ActionValidity" in prefix2
    assert "DragonSleep" in conditional2


@pytest.mark.asyncio
async def test_selector_failure_falls_back_to_all_rules(dag_env):
    behaviors = {"ActionValidity": "Allow.", "DragonSleep": "Sleep.", "General": "General."}
    client = FakeClient(_compiler_reply(behaviors))
    await compile_now(behaviors, {"Dragon": {"state": "asleep"}}, client=client)
    plan = await prepare_turn(
        behaviors,
        command="make noise",
        objects={"Dragon": {"state": "asleep"}},
        client=BoomClient(""),
        level_name=DRAGON,
        trigger="turn",
    )
    assert plan.fallback
    assert plan.prefix == behaviors
    assert plan.suffix == {}
    rows = [row for row in _log_rows(dag_env) if row["event"] == "select"]
    assert rows[-1]["fallback_reason"]
    for field in COMMON_FIELDS:
        assert field in rows[-1]


@pytest.mark.asyncio
async def test_selector_expands_causal_edges(dag_env):
    behaviors = {
        "ActionValidity": "Allow.",
        "Sheep": "Bring the sheep.",
        "Nose": "A meal at the snout.",
        "DragonSleep": "Sleep state.",
        "General": "General.",
    }
    reply = json.loads(_compiler_reply(behaviors))
    reply["rules"]["Sheep"]["always_on"] = False
    reply["rules"]["Nose"]["always_on"] = False
    reply["rules"]["DragonSleep"]["always_on"] = False
    reply["causal_edges"] = [
        {"from": "Sheep", "to": "Nose", "why": "meal at snout"},
        {"from": "Nose", "to": "DragonSleep", "why": "deep sleep"},
    ]
    await compile_now(behaviors, {"Sheep": {}, "Dragon": {}}, client=FakeClient(json.dumps(reply)))
    selector = FakeClient(json.dumps({"selected": ["Sheep"]}))
    plan = await prepare_turn(
        behaviors,
        command="pick up the sheep and bring it to the dragon's nose",
        objects={"Sheep": {"state": "nervous"}, "Dragon": {"state": "asleep"}},
        client=selector,
        level_name=DRAGON,
        trigger="turn",
    )
    assert plan.fallback == ""
    assert plan.selected == ["Sheep"]
    assert plan.expanded == ["Sheep", "Nose", "DragonSleep"]
    assert plan.order == ["Sheep", "Nose", "DragonSleep"]
    assert "Sheep" in plan.suffix and "ActionValidity" in plan.prefix
    rows = [row for row in _log_rows(dag_env) if row["event"] == "select"]
    assert rows[-1]["selected_keys"] == ["Sheep"]
    assert rows[-1]["dag_expanded_keys"] == ["Sheep", "Nose", "DragonSleep"]
    assert rows[-1]["candidate_count"] >= 3
    assert rows[-1]["cost_source"] == "price_table"


@pytest.mark.asyncio
async def test_uncompiled_program_includes_every_rule(dag_env):
    behaviors = {"ActionValidity": "Allow.", "DragonSleep": "Sleep."}
    plan = await prepare_turn(behaviors, command="look", level_name=DRAGON, trigger="turn")
    assert plan.fallback == "uncompiled"
    assert plan.prefix == behaviors


@pytest.mark.asyncio
async def test_arrival_fallback_includes_every_rule(dag_env):
    behaviors = {"ActionValidity": "Allow.", "DragonSleep": "Sleep."}
    await compile_now(behaviors, {}, client=FakeClient(_compiler_reply(behaviors)))
    plan = await prepare_turn(behaviors, command="(arrive)", arrival=True, level_name=DRAGON)
    assert plan.fallback == "arrival"
    assert plan.prefix == behaviors


def test_schedule_compile_is_noop_when_flag_off(monkeypatch, tmp_path):
    monkeypatch.delenv("BEHAVIOR_DAG", raising=False)
    monkeypatch.setenv("BEHAVIOR_DAG_CACHE_DIR", str(tmp_path))
    clear_compile_cache()
    schedule_compile(DRAGON, {"Behaviors": {"A": "a"}, "Objects": {}}, trigger="load")
    assert lookup_compiled({"A": "a"}) is None


def test_unknown_model_cost_is_null_not_fabricated():
    usage = LLMUsage(model="totally-unknown-model", input_tokens=10, output_tokens=4)
    fields = usage_fields(usage)
    assert fields["cost_usd"] is None
    assert fields["cost_source"] is None


def test_turn_log_includes_cost_and_layout_fields(dag_env):
    from core.behavior_dag.runtime import TurnPlan, log_turn_metrics

    plan = TurnPlan(
        prefix={"ActionValidity": "Allow."},
        suffix={"DragonSleep": "Sleep."},
        omitted=["Talking"],
        selector_ms=12.5,
        sha256="abc",
    )
    usage = LLMUsage(
        model="celeris-1-magnus",
        input_tokens=200,
        output_tokens=50,
        reasoning_tokens=8,
        cached_tokens=120,
    )
    client = FakeClient("ok", usage=usage)
    row = log_turn_metrics(
        plan,
        "prompt text",
        latency_ms=80.0,
        usage=usage,
        client=client,
        level_name=DRAGON,
        trigger="turn",
    )
    assert row is not None
    for field in COMMON_FIELDS:
        assert field in row
    assert row["event"] == "turn"
    assert row["prefix_rule_count"] == 1
    assert row["suffix_rule_count"] == 1
    assert row["omitted_rule_count"] == 1
    assert row["cached_tokens"] == 120
    assert row["total_turn_ms"] == 92.5
    assert row["cost_source"] == "price_table"
    assert row["cost_usd"] is not None
    logged = _log_rows(dag_env)[-1]
    assert logged["event"] == "turn"
    assert logged["model"] == "fake-model"


def test_session_prompt_unchanged_when_flag_off(session, monkeypatch):
    monkeypatch.delenv("BEHAVIOR_DAG", raising=False)
    session.load_level(DRAGON)
    with patch("core.prompts.prompt_builder.generate_random_array", return_value=[1] * 10):
        prompt = session.build_turn_prompt("tiptoe quietly")
    assert "- Conditional Rules:" not in prompt
    assert "- Rules:" in prompt
    assert prompt.index("- Rules:") < prompt.index("\n- Object Names:")
