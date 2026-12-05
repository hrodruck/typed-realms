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
    if "guarantees one invariant" in prompt:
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
    rule_prompts = [prompt for prompt in client.calls if "You analyze one rule" in prompt and not prompt.startswith("You answer several")]
    assert rule_prompts, "the omitted unit must be asked again on its own"
    assert any("Rule: Removal" in prompt or "Rule: Capture" in prompt for prompt in rule_prompts)
