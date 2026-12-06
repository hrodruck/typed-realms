"""Incremental LLM analysis: one rule, dependent rules, a turn, and a fresh process."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from core.llm.usage import LLMResult, LLMUsage
from core.prompt_as_code.llm_check import (
    analysis_cache_dir,
    analysis_client,
    clear_llm_cache,
    default_model,
    default_reasoning,
    pair_key,
    refresh_level,
    schedule_level_analysis,
)

PYTHON = Path(__file__).resolve().parents[1]


def _empty_verdict(prompt: str) -> dict:
    if "guarantees an invariant" in prompt:
        return {"guaranteed": False, "sentence": ""}
    return {"findings": []}


def _reply_for(prompt: str) -> str:
    if prompt.startswith("You answer several analysis units"):
        if "Analysis: invariant_entailment" in prompt:
            verdict = {"guaranteed": False, "sentence": ""}
        else:
            verdict = {"findings": []}
        ids = re.findall(r"^### (u\d+)\s*$", prompt, re.M)
        return json.dumps({"units": [{"id": unit_id, **verdict} for unit_id in ids]})
    return json.dumps(_empty_verdict(prompt))


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def generate_with_usage(self, prompt, model=None, reasoning_effort=None):
        self.calls.append(prompt)
        return LLMResult(
            text=_reply_for(prompt),
            usage=LLMUsage(model=model or "fake", input_tokens=4, output_tokens=1),
        )

    async def close(self) -> None:
        return None


def _level() -> dict:
    return {
        "Behaviors": {
            "Capture": "Take the piece.",
            "Removal": "The Capture leaves a Remnant here.",
            "Quiet": "Walk onward.",
        },
        "Glossary": {
            "Capture": {
                "definition": "a capture",
                "role": "notes",
                "invariants": ["A king is never captured."],
            },
            "Remnant": {
                "definition": "what remains",
                "role": "notes",
                "invariants": ["A destroyed thing leaves a Remnant."],
            },
        },
        "RuleContracts": {
            "Capture": {"When": "always", "Prescribes": ["Capture"]},
            "Removal": {"When": "always", "Prescribes": ["Remnant"]},
            "Quiet": {"When": "always", "Prescribes": []},
        },
    }


@pytest.fixture
def cache(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", str(tmp_path))
    clear_llm_cache()
    yield tmp_path
    clear_llm_cache()


def test_cache_dir_follows_the_env_var(cache, monkeypatch: pytest.MonkeyPatch):
    assert analysis_cache_dir() == cache
    monkeypatch.delenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", raising=False)
    local = analysis_cache_dir()
    assert local.name == "prompt_as_code_analysis"
    assert ".cache" in local.parts


def test_one_rule_edit_reanalyzes_only_that_rule(cache):
    client = FakeClient()
    level = _level()
    first = asyncio.run(refresh_level("room", level, client, model="fake-model"))
    # Two rule units share one call, and each concept's entailment is its own call.
    assert first.calls == 3
    level["Behaviors"]["Capture"] = "Take the piece now."
    before = len(client.calls)
    second = asyncio.run(refresh_level("room", level, client, model="fake-model"))
    fresh = "\n".join(client.calls[before:])
    # The edited rule's contradiction unit and its entailment.
    assert second.calls == 2
    assert "Take the piece now." in fresh
    assert "Walk onward." not in fresh


def test_invariant_edit_reanalyzes_only_the_rules_that_use_it(cache):
    client = FakeClient()
    level = _level()
    asyncio.run(refresh_level("room", level, client, model="fake-model"))
    client.calls.clear()
    level["Glossary"]["Capture"]["invariants"] = ["A king is never removed from the board."]
    again = asyncio.run(refresh_level("room", level, client, model="fake-model"))
    # The two contradiction units share a call, plus that concept's entailment.
    assert again.calls == 2
    blob = "\n".join(client.calls)
    assert "Rule: Capture" in blob
    assert "Rule: Removal" in blob
    assert "Rule: Quiet" not in blob


def test_schedule_returns_before_the_model_answers(cache):
    release = threading.Event()

    class Slow:
        async def generate_with_usage(self, prompt, model=None, reasoning_effort=None):
            while not release.is_set():
                await asyncio.sleep(0.01)
            return LLMResult(
                text='{"findings": []}',
                usage=LLMUsage(model="slow", input_tokens=1, output_tokens=1),
            )

    started = time.perf_counter()
    schedule_level_analysis("room", _level(), client=Slow())
    elapsed = time.perf_counter() - started
    release.set()
    assert elapsed < 0.3


def test_a_turn_does_not_schedule_analysis(cache, monkeypatch: pytest.MonkeyPatch):
    from core.engine import GameSession
    from core.levels import LevelRepository

    calls: list[str] = []
    monkeypatch.setattr(
        "core.prompt_as_code.llm_check.schedule_level_analysis",
        lambda *args, **kwargs: calls.append(args[0]),
    )
    session = GameSession(LevelRepository("levels"))
    session.load_level("03_chess")
    assert calls == ["03_chess"]
    session.build_turn_prompt("e2 to e4")
    assert calls == ["03_chess"]


def test_fresh_process_with_the_same_files_makes_no_llm_calls(cache):
    level = _level()
    asyncio.run(refresh_level("room", level, FakeClient(), model="fake-model"))
    assert list(cache.glob("*.json"))
    script = textwrap.dedent(
        """
        import asyncio, json, os, sys
        os.environ["PROMPT_AS_CODE_ANALYSIS_CACHE_DIR"] = sys.argv[1]
        from core.prompt_as_code.llm_check import refresh_level

        class Boom:
            async def generate_with_usage(self, prompt, model=None, reasoning_effort=None):
                raise SystemExit("LLM was called")

        async def main():
            level = json.loads(sys.argv[2])
            run = await refresh_level("room", level, Boom(), model="fake-model")
            print(run.calls)

        asyncio.run(main())
        """
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(PYTHON)
    env["PROMPT_AS_CODE_ANALYSIS_CACHE_DIR"] = str(cache)
    completed = subprocess.run(
        [sys.executable, "-c", script, str(cache), json.dumps(level)],
        cwd=str(PYTHON),
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "0"


def test_unreadable_cache_file_is_a_miss(cache):
    level = _level()
    client = FakeClient()
    asyncio.run(refresh_level("room", level, client, model="fake-model"))
    target = next(cache.glob("*.json"))
    target.write_text("{ not json", encoding="utf-8")
    clear_llm_cache()
    client.calls.clear()
    again = asyncio.run(refresh_level("room", level, client, model="fake-model"))
    assert again.calls == 1
    restored = json.loads(target.read_text(encoding="utf-8"))
    assert isinstance(restored, list)


def test_compile_replaces_analysis_findings_and_ignores_a_removed_cache_file(cache, monkeypatch):
    """A compile rewrites the findings file from rule and entailment only."""
    monkeypatch.setenv("PROMPT_AS_CODE_LLM_MODEL", "fake-model")
    monkeypatch.delenv("CELERIS_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    from core.prompt_as_code.log import compile_log_path, findings_path, read_jsonl, write_findings

    level = _level()
    stale_key = "ab" * 32
    stale = {
        "rule": "Removal",
        "concept": "Capture",
        "invariant": "",
        "sentence": "The Capture leaves a Remnant here.",
        "explanation": "Writes Capture, which the concepts this rule owns do not cover.",
        "severity": "warning",
        "analysis": "read_vs_prescribe",
    }
    (cache / f"{stale_key}.json").write_text(json.dumps([stale]), encoding="utf-8")
    run = asyncio.run(refresh_level("room", level, FakeClient(), model="fake-model"))
    assert all("do not cover" not in item.explanation for item in run.findings)
    path = findings_path("room", analysis=True)
    current = json.loads(path.read_text(encoding="utf-8"))["findings"]
    assert all(item.get("analysis") != "read_vs_prescribe" for item in current)
    assert all("do not cover" not in (item.get("explanation") or "") for item in current)
    assert (cache / f"{stale_key}.json").is_file()

    write_findings("room", list(current) + [stale], analysis=True)
    schedule_level_analysis("room", level, trigger="load")
    rewritten = json.loads(path.read_text(encoding="utf-8"))["findings"]
    assert rewritten == current
    rows = read_jsonl(compile_log_path())
    assert rows
    assert all(row.get("analysis") != "read_vs_prescribe" for row in rows)
    assert all(row.get("subject_type") != "read_vs_prescribe" for row in rows)
    start = next(row for row in rows if row["event"] == "compile_start")
    assert set(start["units"]) == {"rule", "invariant_entailment"}


def test_analysis_settings_ignore_the_game_turn_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("CELERIS_MODEL", "celeris-1")
    monkeypatch.setenv("CELERIS_REASONING_EFFORT", "low")
    monkeypatch.setenv("CELERIS_THINKING", "off")
    monkeypatch.setenv("CELERIS_API_URL", "https://inference.celeris.ai/celeris-1/v1")
    monkeypatch.setenv("CELERIS_API_KEY", "test-key")
    monkeypatch.delenv("PROMPT_AS_CODE_LLM_MODEL", raising=False)
    monkeypatch.delenv("PROMPT_AS_CODE_LLM_REASONING", raising=False)
    monkeypatch.delenv("PROMPT_AS_CODE_LLM_PROVIDER", raising=False)
    assert default_model() == "celeris-1-magnus"
    assert default_reasoning() == "xhigh"
    client = analysis_client()
    try:
        assert client.default_model == "celeris-1-magnus"
        assert client.api_url == "https://inference.celeris.ai/celeris-1-magnus/v1"
        body = client._body(
            "celeris-1-magnus",
            [{"role": "user", "content": "hi"}],
            None,
            default_reasoning(),
        )
        assert body["model"] == "celeris-1-magnus"
        assert body["reasoning_effort"] == "xhigh"
        assert "enable_thinking" not in json.dumps(body)
    finally:
        asyncio.run(client.close())
    monkeypatch.setenv("PROMPT_AS_CODE_LLM_REASONING", "high")
    assert default_reasoning() == "xhigh"
    monkeypatch.setenv("PROMPT_AS_CODE_LLM_REASONING", "medium")
    assert default_reasoning() == "medium"
    monkeypatch.setenv("PROMPT_AS_CODE_LLM_MODEL", "celeris-1")
    assert default_model() == "celeris-1"


def test_pair_key_ignores_rule_order():
    material = {"rules": ["A", "B"]}
    assert pair_key("A", "B", material, "m") == pair_key("B", "A", material, "m")
    assert pair_key("A", "B", material, "m") != pair_key("A", "C", material, "m")


def test_two_invariants_of_one_concept_share_one_call_and_two_files(cache):
    from core.prompt_as_code.llm_check import plan_entailment_units

    level = _level()
    level["Glossary"]["Capture"]["invariants"] = [
        "A king is never captured.",
        "A captured piece leaves the board.",
    ]
    planned = [
        item for item in plan_entailment_units(level, "fake-model")
        if item[0].material.get("concept") == "Capture"
    ]
    assert len(planned) == 2
    assert planned[0][1] != planned[1][1]
    client = FakeClient()
    asyncio.run(refresh_level("room", level, client, model="fake-model"))
    capture_batches = [
        prompt for prompt in client.calls
        if prompt.startswith("You answer several analysis units")
        and "Analysis: invariant_entailment" in prompt
        and "A king is never captured." in prompt
        and "A captured piece leaves the board." in prompt
    ]
    assert len(capture_batches) == 1
    for _unit, key in planned:
        assert (cache / f"{key}.json").is_file()


def test_a_missing_batch_id_is_retried_and_not_guessed(cache):
    level = _level()

    class DropSecond(FakeClient):
        async def generate_with_usage(self, prompt, model=None, reasoning_effort=None):
            self.calls.append(prompt)
            if prompt.startswith("You answer several analysis units") and "Analysis: rule" in prompt:
                return LLMResult(
                    text=json.dumps({"units": [{"id": "u1", "findings": []}]}),
                    usage=LLMUsage(model="fake", input_tokens=4, output_tokens=1),
                )
            return LLMResult(
                text=_reply_for(prompt),
                usage=LLMUsage(model="fake", input_tokens=4, output_tokens=1),
            )

    client = DropSecond()
    asyncio.run(refresh_level("room", level, client, model="fake-model"))
    rule_prompts = [prompt for prompt in client.calls if "You analyze a rule" in prompt and not prompt.startswith("You answer several")]
    assert rule_prompts, "the omitted unit must be asked again on its own"
    assert any("Rule: Removal" in prompt or "Rule: Capture" in prompt for prompt in rule_prompts)


def _material_level() -> dict:
    return {
        "Behaviors": {
            "Mover": "Each turn the actor moves one step. A check of the path happens first.",
            "Judge": "After a move, test whether the Check Status holds. Reply \"check\" to confirm.",
            "Ender": "When the game is over, announce checkmate.",
        },
        "Glossary": {
            "Check": {"definition": "a threat", "role": "notes", "invariants": ["A threat is explicit."]},
            "Check Status": {"definition": "a flag", "role": "notes", "invariants": ["The flag is boolean."]},
            "Checkmate": {"definition": "the end", "role": "notes", "invariants": ["The end is final."]},
        },
        "RuleContracts": {
            "Mover": {"When": "always", "Prescribes": []},
            "Judge": {"When": "always", "Prescribes": []},
            "Ender": {"When": "always", "Prescribes": []},
        },
    }


def _concepts_of(level: dict, rule: str, cache_dir) -> list[str]:
    from core.prompt_as_code.llm_check import plan_rule_units

    # A rule that mentions no concept has no unit at all.
    unit = next((item for item, _key in plan_rule_units(level, "fake-model") if item.rule == rule), None)
    return list((unit.material.get("glossary") or {}).keys()) if unit else []


def test_a_lowercase_mention_resolves_but_only_as_a_whole_word(cache):
    level = _material_level()
    # "check of the path" resolves Check. "checkmate" is its own word and stays out.
    assert _concepts_of(level, "Mover", cache) == ["Check"]
    assert _concepts_of(level, "Ender", cache) == ["Checkmate"]


def test_a_multi_word_name_resolves_in_any_case_and_a_quoted_example_does_not(cache):
    level = _material_level()
    # "Check Status" resolves as written, and Check matches its own word as it always did.
    # The quoted "check" in the text is an example, not a mention.
    assert _concepts_of(level, "Judge", cache) == ["Check", "Check Status"]
    level["Behaviors"]["Judge"] = "Test the CHECK   status. Reply \"checkmate\" to confirm."
    # The whitespace run and the case do not matter. Check also matches its own word, as before.
    assert _concepts_of(level, "Judge", cache) == ["Check", "Check Status"]


def test_material_of_an_exact_case_mention_does_not_change(cache):
    from core.prompt_as_code.llm_check import plan_rule_units

    before = {unit.rule: key for unit, key in plan_rule_units(_level(), "fake-model")}
    after = {unit.rule: key for unit, key in plan_rule_units(_level(), "fake-model")}
    assert before == after
    unit = next(u for u, _ in plan_rule_units(_level(), "fake-model") if u.rule == "Capture")
    assert list(unit.material["glossary"]) == ["Capture"]


def _related_level() -> dict:
    level = _level()
    level["Glossary"]["Capture"]["invariants"] = ["A king is never captured, and a Remnant stays."]
    return level


def test_an_invariant_that_names_another_concept_gets_its_owner_rules_as_context(cache):
    from core.prompt_as_code.llm_check import plan_entailment_units

    planned = {
        (unit.material["concept"], unit.material["invariant"]): (unit, key)
        for unit, key in plan_entailment_units(_related_level(), "fake-model")
    }
    unit, key = planned[("Capture", "A king is never captured, and a Remnant stays.")]
    assert [item["rule"] for item in unit.material["related"]] == ["Removal"]
    assert [item["rule"] for item in unit.material["rules"]] == ["Capture"]
    plain, plain_key = planned[("Remnant", "A destroyed thing leaves a Remnant.")]
    assert "related" not in plain.material
    assert key != plain_key


def test_related_rules_are_read_for_meaning_and_are_never_support(cache):
    from core.prompt_as_code.llm_check import _entailment_prompt, plan_entailment_units

    unit, _key = next(
        item for item in plan_entailment_units(_related_level(), "fake-model")
        if item[0].material["concept"] == "Capture"
    )
    prompt = _entailment_prompt(unit.rule, unit.material)
    assert "The Capture leaves a Remnant here." in prompt
    assert "Quote support only from the Rules above" in prompt
    assert "Owned by" in prompt and "Removal" not in prompt.split("Owned by")[1].splitlines()[0]
    client = FakeClient()
    asyncio.run(refresh_level("room", _related_level(), client, model="fake-model"))
    # A lone unit goes out as a single prompt, a group as a batch. Both carry the context.
    mine = [
        call for call in client.calls
        if "a Remnant stays." in call
        and ("Analysis: invariant_entailment" in call or "guarantees an invariant" in call)
    ]
    assert mine
    for call in mine:
        assert "Context rules." in call
        assert "Rule: Removal (owns Remnant)" in call


def test_an_unowned_named_concept_adds_no_context(cache):
    from core.prompt_as_code.llm_check import plan_entailment_units

    level = _related_level()
    level["RuleContracts"]["Removal"]["Prescribes"] = []
    for unit, _key in plan_entailment_units(level, "fake-model"):
        if unit.material["concept"] == "Capture":
            assert "related" not in unit.material


def test_a_quoted_example_alone_is_not_a_mention(cache):
    level = _material_level()
    level["Behaviors"]["Judge"] = 'Reply "check" to confirm, or "{check}" for the template.'
    assert _concepts_of(level, "Judge", cache) == []


def _keys(level, model="fake-model", reasoning=None):
    from core.prompt_as_code.llm_check import plan_entailment_units, plan_rule_units

    return (
        [key for _u, key in plan_rule_units(level, model, reasoning)],
        [key for _u, key in plan_entailment_units(level, model, reasoning)],
    )


def test_the_key_changes_with_the_model_and_the_reasoning_effort(cache):
    base = _keys(_related_level(), reasoning="xhigh")
    assert base == _keys(_related_level(), reasoning="xhigh")
    for other in (_keys(_related_level(), reasoning="low"), _keys(_related_level(), model="other-model", reasoning="xhigh")):
        for before, after in zip(base, other):
            assert before and not set(before) & set(after)
    # No argument means the configured effort, so the default planner matches it.
    assert _keys(_related_level()) == _keys(_related_level(), reasoning=default_reasoning())


def test_editing_the_prompt_wording_changes_the_key_without_a_version_bump(cache, monkeypatch):
    from core.prompt_as_code import llm_check, prompts

    before = _keys(_related_level(), reasoning="xhigh")
    llm_check.template_digest.cache_clear()
    monkeypatch.setattr(prompts, "ENTAILMENT_INSTRUCTIONS", prompts.ENTAILMENT_INSTRUCTIONS + " Be brief.")
    try:
        after = _keys(_related_level(), reasoning="xhigh")
    finally:
        llm_check.template_digest.cache_clear()
    assert not set(before[1]) & set(after[1])
    assert before[0] == after[0], "rule units do not use the entailment wording"


def test_single_and_batched_prompts_say_the_same_thing(cache):
    from core.prompt_as_code import prompts
    from core.prompt_as_code.batch import batch_prompt
    from core.prompt_as_code.llm_check import _entailment_prompt, _prompt, plan_entailment_units, plan_rule_units

    level = _related_level()
    entail = [(unit, "", "") for unit, _k in plan_entailment_units(level, "m", "low")]
    capture = [item for item in entail if item[0].material["concept"] == "Capture"]
    single = _entailment_prompt("", capture[0][0].material)
    batch = batch_prompt("invariant_entailment", [("u1", capture[0]), ("u2", capture[0])])
    for shared in (
        prompts.ENTAILMENT_INSTRUCTIONS,
        prompts.entailment_material(capture[0][0].material),
        prompts.CONTEXT_HEADER,
    ):
        assert shared in single and shared in batch
    unit = next(u for u, _k in plan_rule_units(level, "m", "low") if u.rule == "Capture")
    rule_single = _prompt(unit.rule, unit.material)
    rule_batch = batch_prompt("rule", [("u1", (unit, "", "")), ("u2", (unit, "", ""))])
    for shared in (prompts.RULE_INSTRUCTIONS, prompts.rule_unit_block(unit.rule, unit.material)):
        assert shared in rule_single and shared in rule_batch


def test_chess_own_king_invariant_belongs_to_the_move_concepts_not_to_check():
    data = json.loads((PYTHON / "levels" / "03_chess.json").read_text(encoding="utf-8"))
    glossary = data["Glossary"]
    for color, move in (("White", "WhiteMove"), ("Black", "BlackMove")):
        sentence = f"No accepted {color} move leaves the {color} king in Check."
        assert sentence in glossary[move]["invariants"]
        assert not any(sentence in entry.get("invariants", []) for name, entry in glossary.items() if name != move)
