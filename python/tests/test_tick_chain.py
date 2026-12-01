"""Tick-chain mode: router/solver split, Next Actions parsing, API chain flow, bench config."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.engine import TurnOrchestrator
from core.engine.tick_chain import TickRouter, create_tick_router, router_escalates
from core.headless import bench_models as bm
from core.llm import OpenRouterClient
from core.main import app
from core.parser import ResponseParser
from core.prompts.prompt_builder import ROUTER_INSTRUCTION, build_turn_prompt_v2

_MOCK = TurnOrchestrator.__new__(TurnOrchestrator)


def _reply(view: str, next_actions: str) -> str:
    body = _MOCK._get_mock_turn_response("look")
    body = body.replace("You wait and observe your surroundings.", view)
    return body.replace("### Optional Object Updates", f"### Next Actions\n{next_actions}\n\n### Optional Object Updates", 1)


class _Scripted:
    def __init__(self, replies: list[str], model: str):
        self.replies = list(replies)
        self.prompts: list[str] = []
        self.default_model = model

    async def generate(self, prompt: str, model: Any = None) -> str:
        self.prompts.append(prompt)
        return self.replies.pop(0)

    async def close(self):
        pass


def test_router_escalates_without_response_block():
    assert router_escalates("True")
    assert router_escalates("")
    assert router_escalates("I think this is complex")
    assert not router_escalates("<response>\n### Player View\nok\n</response>")


def test_chain_prompt_only_differs_in_chain_mode():
    data = {"objects": {}, "grid": [], "behaviors": {}, "states": {}}
    plain = build_turn_prompt_v2(data, "look")
    chained = build_turn_prompt_v2(data, "look", chain=True)
    assert "Next Actions" not in plain and "one tick" not in plain
    assert "### Next Actions" in chained and "FIRST atomic action" in chained
    assert "True" in ROUTER_INSTRUCTION
    assert "walk" not in ROUTER_INSTRUCTION.lower() and "mov" not in ROUTER_INSTRUCTION.lower()
    assert "exactly one action" in chained and "### Reasoning" not in chained  # chain default: no reasoning


def test_reasoning_section_toggle(monkeypatch):
    data = {"objects": {}, "grid": [], "behaviors": {}, "states": {}}
    monkeypatch.delenv("TURN_REASONING_SECTION", raising=False)
    monkeypatch.delenv("TICK_REASONING_SECTION", raising=False)
    assert "### Reasoning" in build_turn_prompt_v2(data, "look")
    monkeypatch.setenv("TURN_REASONING_SECTION", "off")
    off = build_turn_prompt_v2(data, "look")
    assert "### Reasoning" not in off and "### Data Interpretation" not in off and "### Grid Reasoning" not in off
    assert "Do not accept player commands" in off and "### Grid Delta" in off
    monkeypatch.setenv("TICK_REASONING_SECTION", "on")
    assert "### Reasoning" in build_turn_prompt_v2(data, "look", chain=True)
    reply = _reply("You look.", "")  # a reply with no reasoning sections still parses
    sections = ResponseParser().parse_response_sections(reply.replace("### Reasoning", "### Player View"))
    assert sections["player_view"]


def test_default_tick_router_is_magnus(monkeypatch):
    for k in ("PROVIDER", "MODEL", "THINKING", "REASONING_EFFORT"):
        monkeypatch.delenv(f"TICK_ROUTER_{k}", raising=False)
        monkeypatch.delenv(f"TICK_SOLVER_{k}", raising=False)
    monkeypatch.setenv("CELERIS_API_KEY", "k")
    monkeypatch.setenv("CELERIS_THINKING", "on")
    tr = create_tick_router()
    assert type(tr.router).__name__ == "CelerisClient" and type(tr.solver).__name__ == "CelerisClient"
    assert tr.router.default_model == tr.solver.default_model == "celeris-1-magnus"
    assert tr.router.thinking is False
    assert tr.solver.thinking is True and tr.solver.reasoning_effort == "low"
    monkeypatch.setenv("TICK_SOLVER_PROVIDER", "openrouter")
    monkeypatch.setenv("TICK_SOLVER_MODEL", "meta/muse-ember")
    monkeypatch.setenv("TICK_SOLVER_REASONING_EFFORT", "medium")
    monkeypatch.setenv("OPEN_ROUTER_API_KEY", "k")
    tr2 = create_tick_router()
    assert type(tr2.solver).__name__ == "OpenRouterClient" and tr2.solver.muse_ember_effort == "medium"


def test_parser_reads_next_actions():
    p = ResponseParser()
    assert p.parse_response_sections(_reply("x", "walk to the door, then force it"))["next_actions"] == \
        "walk to the door, then force it"
    for empty in ("", "None", "[]", "(empty)"):
        assert p.parse_response_sections(_reply("x", empty))["next_actions"] == ""
    assert p.parse_response_sections(_MOCK._get_mock_turn_response("look"))["next_actions"] == ""


@pytest.mark.asyncio
async def test_tick_router_simple_and_escalated():
    simple = _reply("You walk.", "")
    router = _Scripted([simple, "True"], "haiku")
    solver = _Scripted([_reply("You force it.", "")], "muse")
    tr = TickRouter(router, solver)
    r1 = await tr.resolve("P", "P+R")
    assert (r1.route, r1.model, r1.text) == ("simple", "haiku", simple) and not solver.prompts
    r2 = await tr.resolve("P2", "P2+R")
    assert (r2.route, r2.model) == ("escalated", "muse")
    assert router.prompts == ["P+R", "P2+R"] and solver.prompts == ["P2"]


@pytest.mark.asyncio
async def test_openrouter_pins_provider_and_haiku_effort():
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}],
                                         "usage": {"prompt_tokens": 10, "completion_tokens": 2}})

    client = OpenRouterClient(api_key="k", api_url="https://example.invalid/v1",
                              default_model="anthropic/claude-haiku-5.5", reasoning_effort="none",
                              provider_order=["azure", "anthropic", "google-vertex"], allow_fallbacks=False)
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    result = await client.generate_with_usage("p")
    body = captured["body"]
    assert body["reasoning"] == {"effort": "none"} and "reasoning_effort" not in body
    assert body["provider"] == {"order": ["azure", "anthropic", "google-vertex"], "allow_fallbacks": False}
    assert result.text == "ok" and result.usage.input_tokens == 10
    await client.close()


@pytest.mark.asyncio
async def test_api_chain_continues_and_new_command_replaces(monkeypatch):
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_REACTION_MS", "2000")
    monkeypatch.setenv("TICK_CHAIN_MAX", "2")
    router = _Scripted([_reply("Tick one.", "then step two, then three"), "True"], "haiku")
    solver = _Scripted([_reply("Tick two.", "three")], "muse")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, solver))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        assert (await client.post(f"/sessions/{sid}/start?use_mock=true")).status_code == 200
        main_module._sessions[sid]["orchestrator"].llm_client = None

        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "do a long thing"})).json()
        assert s1["narrative"] == "Tick one."
        assert s1["pending_actions"] == "then step two, then three"
        assert s1["chain_tick"] == 1 and s1["reaction_window_ms"] == 2000

        s2 = (await client.post(f"/sessions/{sid}/command",
                                json={"command": "ignored", "continue_chain": True})).json()
        assert s2["narrative"] == "Tick two."
        assert s2["pending_actions"] == ""  # TICK_CHAIN_MAX=2 reached
        assert "then step two, then three" in router.prompts[1]
        turn = s2["turn_number"]

        idle = (await client.post(f"/sessions/{sid}/command",
                                  json={"command": "x", "continue_chain": True})).json()
        assert idle["turn_number"] == turn and idle["pending_actions"] == ""


@pytest.mark.asyncio
async def test_api_chain_off_ignores_next_actions(monkeypatch):
    monkeypatch.delenv("TICK_CHAIN", raising=False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        s = (await client.post(f"/sessions/{sid}/command?use_mock=true", json={"command": "look"})).json()
        assert s["pending_actions"] == "" and s["chain_tick"] == 0 and s["reaction_window_ms"] == 0


@pytest.mark.asyncio
async def test_bench_chain_dry_run_logs_ticks(tmp_path):
    cmds = tmp_path / "cmds.txt"
    cmds.write_text("look around\nsummon a crowbar, then walk to the door and force it\n", encoding="utf-8")
    out = tmp_path / "bench"
    assert await bm.main(["--dry-run", "--configs", "chain-magnus", "--commands", str(cmds),
                          "--out-dir", str(out)]) == 0
    log = [json.loads(l) for l in (out / "logs" / "chain-magnus-run1.jsonl").read_text(encoding="utf-8").splitlines()]
    ticks = [r for r in log if r["turn"] == 2]
    assert [r["tick"] for r in ticks] == [1, 2, 3]
    assert ticks[0]["route"] == "escalated" and ticks[1]["route"] == "simple"
    assert ticks[0]["next_actions"] == "walk to the door and force it"
    assert ticks[-1]["command_ticks"] == 3 and ticks[-1]["command_total_ms"] != ""
    assert all("state_diff" in r and "narration" in r for r in ticks)
    assert "escalated_pct" in (out / "summary.txt").read_text(encoding="utf-8")
