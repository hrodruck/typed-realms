import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.engine.timeline import TimelineEvent
from core.engine.timeline import TimelineConfig
from core.engine.timeline_runner import TimelineSessionRunner
from core.llm.usage import LLMResult, LLMUsage
from core.headless import paths


def make_runner(tmp_path, monkeypatch):
    level = json.loads((Path(__file__).resolve().parents[1] / "levels" / "12_timeline.json").read_text())
    repo = SimpleNamespace(
        get_level=lambda n: level if n == "12_timeline" else None,
        list_levels=lambda: ["12_timeline"],
    )
    monkeypatch.setattr(paths, "LLM_LOGS_DIR", tmp_path)
    return TimelineSessionRunner(
        "timeline-batch6",
        {"orchestrator": SimpleNamespace(session=SimpleNamespace(level_repo=repo))},
        "12_timeline",
    )


@pytest.mark.asyncio
async def test_scheduling_does_not_advance_playback_and_attempts_are_logged(tmp_path, monkeypatch):
    r = make_runner(tmp_path, monkeypatch)
    monkeypatch.setattr(r, "_elapsed_s", lambda: 2.8)
    room = r.current_room()
    room.prefilled = True
    room.horizon_until = 10.0
    room.schedule = [TimelineEvent(id="old", at=3.0, kind="intent", actor="Rat")]
    r.enqueue_player_command("look around")

    profiles = []
    replies = [
        LLMResult("", LLMUsage("inkling-2-small", 1, 1), finish_reason="length", reasoning="first reasoning"),
        LLMResult(
            json.dumps({"horizon_until": 99, "events": [{"at": 7.5, "actor": "Rat", "narration": ""}]}),
            LLMUsage("inkling-2-small", 1, 1),
            finish_reason="stop",
            reasoning="second reasoning",
        ),
    ]

    class Client:
        async def generate_with_usage(self, prompt):
            if len(profiles) == 1:
                # At 3.0 s the previously scheduled event must still play on time.
                played = r.world.advance_to(3.0)
                assert [p.event.id for p in played] == ["old"]
            return replies[len(profiles) - 1]

    def client_for(profile):
        profiles.append(profile)
        return Client()

    monkeypatch.setattr(r, "_client_for", client_for)
    await r._run_one_call("12_timeline", "reacting")

    assert r.world.now == 3.0
    assert len(profiles) == 2 and profiles[0] is profiles[1]
    assert profiles[0].reasoning_effort == "medium"
    assert profiles[0].max_completion_tokens == 12000
    assert room.horizon_until == 17.3
    turns = tmp_path / "timeline-batch6" / "turns"
    assert "first reasoning" in next(turns.glob("001_*_reasoning.txt")).read_text()
    assert "second reasoning" in next(turns.glob("002_*_reasoning.txt")).read_text()
    assert len(list(turns.glob("*_prompt.txt"))) == 2
    assert "horizon_until" in next(turns.glob("002_*_response.txt")).read_text()


def test_live_timeline_refill_settings():
    levels = Path(__file__).resolve().parents[1] / "levels"
    for name in ["12_timeline", "timeline_east", "timeline_west", "timeline_medusa", "timeline_exit"]:
        cfg = TimelineConfig.from_level(json.loads((levels / (name + ".json")).read_text()))
        refill = cfg.profiles["refill"]
        assert (refill.horizon_s, refill.refill_threshold_s, refill.max_completion_tokens) == (38.0, 20.0, 12000)
        assert (refill.provider, refill.model, refill.reasoning_effort) == ("openrouter", "moonshotai/kimi-k3.2-flash", "low")
        for other in ("reacting", "player_fast"):
            assert cfg.profiles[other].provider == "cerebras"
