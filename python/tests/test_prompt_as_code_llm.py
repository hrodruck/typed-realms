"""Incremental LLM analysis: one rule, dependent rules, a turn, and a fresh process."""

from __future__ import annotations

import asyncio
import json
import os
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
    clear_llm_cache,
    pair_key,
    refresh_level,
    schedule_level_analysis,
)

PYTHON = Path(__file__).resolve().parents[1]


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def generate_with_usage(self, prompt, model=None, reasoning_effort=None):
        self.calls.append(prompt)
        return LLMResult(
            text='{"findings": []}',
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
    assert first.calls == 2  # Capture and Removal; Quiet has no invariant
    level["Behaviors"]["Capture"] = "Take the piece now."
    second = asyncio.run(refresh_level("room", level, client, model="fake-model"))
    assert second.calls == 1
    assert "Take the piece now." in client.calls[-1]
    assert "Walk onward." not in client.calls[-1]


def test_invariant_edit_reanalyzes_only_the_rules_that_use_it(cache):
    client = FakeClient()
    level = _level()
    asyncio.run(refresh_level("room", level, client, model="fake-model"))
    client.calls.clear()
    level["Glossary"]["Capture"]["invariants"] = ["A king is never removed from the board."]
    again = asyncio.run(refresh_level("room", level, client, model="fake-model"))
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
    assert json.loads(target.read_text(encoding="utf-8")) == []


def test_pair_key_ignores_rule_order():
    material = {"rules": ["A", "B"]}
    assert pair_key("A", "B", material, "m") == pair_key("B", "A", material, "m")
    assert pair_key("A", "B", material, "m") != pair_key("A", "C", material, "m")
