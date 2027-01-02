import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from fastapi.testclient import TestClient

import core.main as main_module
from core.engine.orchestrator import TurnOrchestrator, generate_text
from core.engine.timeline import TimelineEvent
from core.llm import cerebras_client
from core.llm.cerebras_client import CerebrasClient
from core.llm.scene_config import parse_scene_llm, parse_scene_tick_arrival
from core.prompts.timeline_prompt import parse_timeline_response

LEVELS = Path(__file__).resolve().parents[1] / "levels"


def level(name):
    return json.loads((LEVELS / f"{name}.json").read_text(encoding="utf-8"))


async def run_call(name, reasons, *, arrival=False, streamed=False):
    data = level(name)
    cfg = parse_scene_tick_arrival(data) if arrival else parse_scene_llm(data)
    caps = []

    def handler(request):
        body = json.loads(request.content)
        caps.append(body.get("max_completion_tokens"))
        reason = reasons[min(len(caps) - 1, len(reasons) - 1)]
        if body.get("stream"):
            chunks = [
                {"choices": [{"delta": {"content": "reply"}, "finish_reason": None}]},
                {"choices": [{"delta": {}, "finish_reason": reason}]},
            ]
            content = "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, text=content, headers={"content-type": "text/event-stream"})
        return httpx.Response(200, json={"choices": [{"message": {"content": "reply"}, "finish_reason": reason}]})

    client = CerebrasClient(api_key="test-key", max_completion_tokens=cfg.max_completion_tokens if cfg else None)
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    logged = Mock()
    owner = SimpleNamespace(
        session=SimpleNamespace(current_level_template=lambda: data),
        _prompt_cache_key=lambda: name,
        _last_prompt_sent="prompt",
        _log_llm_interaction=logged,
    )
    try:
        with TurnOrchestrator._one_tool_output_cap(owner, arrival=arrival, command="look"):
            result = await generate_text(client, "prompt", on_text=(lambda text: None) if streamed else None)
        return result, caps, logged
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize("name,arrival", [
    ("00_prompt_warrior", False),
    ("prompt_warrior_east", True),
    ("00_prompt_warrior", False),
    ("prompt_warrior_medusa", True),
])
async def test_one_tool_retries_cut_off_reply(monkeypatch, name, arrival, streamed):
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    monkeypatch.setattr(cerebras_client.asyncio, "sleep", sleep)
    result, caps, logged = await run_call(name, ["length", "stop"], arrival=arrival, streamed=streamed)
    assert result == "reply"
    assert caps == [7000, 12288]
    assert waits == [cerebras_client.OUTPUT_CAP_RETRY_WAIT_SECONDS]
    assert logged.call_count == 1


@pytest.mark.asyncio
async def test_one_tool_success_and_only_one_retry(monkeypatch):
    async def sleep(seconds):
        pass

    monkeypatch.setattr(cerebras_client.asyncio, "sleep", sleep)
    _, caps, logged = await run_call("00_prompt_warrior", ["stop"])
    assert caps == [7000] and logged.call_count == 0
    _, caps, logged = await run_call("00_prompt_warrior", ["length", "length", "stop"])
    assert caps == [7000, 12288] and logged.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("name,arrival,expected", [
    ("10_oakhaven_square", False, 32768),
    ("10_oakhaven_square", True, 16000),
    ("02_dont_wake_the_dragon", False, 12288),
])
async def test_other_realms_keep_caps(monkeypatch, name, arrival, expected):
    monkeypatch.delenv("CEREBRAS_MAX_COMPLETION_TOKENS", raising=False)
    _, caps, logged = await run_call(name, ["length", "stop"], arrival=arrival)
    assert caps == [expected] and logged.call_count == 0


@pytest.mark.skip(reason='Uses the archived Timeline realm (12_timeline); archived realms are not tested.')
def test_timeline_action_duration_and_silent_parsing():
    rooms = [level("12_timeline")] + [level(p.stem) for p in sorted(LEVELS.glob("timeline_*.json"))]
    prefix = list(rooms[0]["Behaviors"].items())[:27]
    assert prefix[-1][0] == "ActionDuration"
    for room in rooms:
        assert list(room["Behaviors"].items())[:27] == prefix
    assert "Speed:" in rooms[0]["Objects"]["PlayerBody"]["state"]
    for narration in ({}, {"narration": ""}, {"narration": None}):
        events, _, err = parse_timeline_response(json.dumps({
            "horizon_until": 16,
            "events": [{"at": 5, "actor": "Rat", "object_updates": {"Rat": {"state": "resting"}}, **narration}],
        }))
        assert err is None and events[0].narration == "" and events[0].object_updates


@pytest.mark.skip(reason='Uses the archived Timeline realm (12_timeline); archived realms are not tested.')
def test_timeline_plan_and_queued_commands(monkeypatch):
    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", None)
    from core.engine.timeline_runner import TimelineSessionRunner
    monkeypatch.setattr(TimelineSessionRunner, "start", lambda self: None)
    client = TestClient(main_module.app)
    sid = "batch5-timeline-test"
    try:
        start = client.post(f"/sessions/{sid}/start", params={"starting_level": "12_timeline", "use_mock": "true"})
        assert start.status_code == 200
        assert start.json()["pending_actions"] == ""
        for text in ("look around", "summon crowbar"):
            response = client.post(f"/sessions/{sid}/command", json={"command": text})
            assert response.status_code == 200
        assert response.json()["queued_commands"] == ["look around", "summon crowbar"]
        assert response.json()["queued"] is False

        entry = main_module._sessions[sid]
        runner = entry["timeline_runner"]
        room = runner.current_room()
        first, second = runner.queued_display_commands
        room.schedule = [
            TimelineEvent(id="rat", at=1, kind="intent", actor="Rat", narration="The rat moves."),
            TimelineEvent(id="p1", at=2, kind="intent", actor="PlayerBody", narration="You look around.", source_command_ids=[first.id]),
            TimelineEvent(id="p2", at=4, kind="intent", actor="PlayerBody", narration="", source_command_ids=[second.id]),
        ]
        state = client.get(f"/sessions/{sid}/state").json()
        assert state["pending_actions"] == "look around; summon crowbar"
        assert state["suggestion"] == "look around; summon crowbar"

        room.schedule = [room.schedule[-1]]
        assert client.get(f"/sessions/{sid}/state").json()["pending_actions"] == "summon crowbar"
        room.schedule = [TimelineEvent(id="rat", at=5, kind="intent", actor="Rat", narration="The rat moves.")]
        state = client.get(f"/sessions/{sid}/state").json()
        assert state["pending_actions"] == "" and state["suggestion"] == ""
    finally:
        client.post(f"/sessions/{sid}/close")
