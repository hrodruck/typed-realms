"""Tick-chain mode: router/solver split, Next Actions parsing, API chain flow, bench config."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.engine import TurnOrchestrator, session as session_module
from core.engine.tick_chain import (
    TickRouter, create_tick_router, next_reaction_window_ms, router_clearly_escalates,
    router_escalates,
)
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


def test_router_escalates_wrapped_true():
    """A router True must escalate even when wrapped the way a turn reply is."""
    cases = [
        "True",
        "true.",
        "**True**",
        '"True"',
        "`True`",
        "<response>True</response>",
        "<response>\n### Player View\nTrue\n</response>",
        "<response>\n### Player View\nTrue.\n\n### Next Actions\n\n</response>",
        "```\nTrue\n```",
        " <response>\nTrue\n</response> ",
    ]
    for raw in cases:
        assert router_escalates(raw), raw
        assert router_clearly_escalates(raw), raw
        assert ResponseParser.streaming_player_view(raw) == ""
        assert ResponseParser().extract_player_view(raw) == ""
    # Real narration must not be treated as an escalate token.
    walk = "<response>\n### Player View\nYou walk north.\n</response>"
    assert not router_escalates(walk)
    assert not router_clearly_escalates("<response>")
    assert not router_clearly_escalates("T")
    assert not router_clearly_escalates("### Player View\nYou walk")
    assert ResponseParser.streaming_player_view(walk) == "You walk north."


def test_chain_prompt_only_differs_in_chain_mode():
    data = {"objects": {}, "grid": [], "behaviors": {}, "states": {}}
    plain = build_turn_prompt_v2(data, "look")
    chained = build_turn_prompt_v2(data, "look", chain=True)
    assert "Next Actions" not in plain and "one tick" not in plain
    assert "### Next Actions" in chained and "FIRST atomic action" in chained
    assert ROUTER_INSTRUCTION == (
        "\nBefore answering, decide: resolve this tick yourself, or escalate it to a better model. "
        "Follow this room's Routing rule; when it lists the action as clear, resolve it. "
        "To escalate, return only: True\n"
    )
    assert "walk" not in ROUTER_INSTRUCTION.lower() and "mov" not in ROUTER_INSTRUCTION.lower()
    assert "unsure" not in ROUTER_INSTRUCTION.lower()
    assert ROUTER_INSTRUCTION not in chained  # solver prompt stays free of the True escape
    assert "exactly one action" in chained and "### Reasoning" in chained  # chain default: reasoning on
    assert (
        "When that action needs the player somewhere else first, such as next to an object, "
        "the first action is a Move toward it, and the original action goes under ### Next Actions."
    ) in chained
    assert (
        "Under ### Next Actions, list only the remaining steps the player's Command explicitly "
        "asked for, in short plain player-facing words. Something the player only talks about, wonders about or supposes is not a step. Never invent new steps or workarounds, "
        "and never include rules, checks, or hidden details. Leave ### Next Actions empty when "
        "the Command is done, or when this tick hits a new obstacle, warning, threat, failure, "
        "or damage (unless the player explicitly asked to keep retrying). Leaving the room does "
        "not end them."
    ) in chained
    assert "the rest no longer makes sense" not in chained
    assert "How many seconds the player has to type before the next tick." in chained


def test_routing_behaviors_guide_the_router_not_the_solver():
    """Routing judgment lives in Behaviors (already in the shared turn prompt). The text
    never tells the solver to emit True; only ROUTER_INSTRUCTION, appended on the router
    call, describes that escape."""
    from tests.test_helpers import load_v2_level

    opener = "When deciding whether to escalate to a better model, resolve the action yourself"
    template = (
        "When deciding whether to escalate to a better model, resolve the action yourself "
        "if the outcome is clear, for example walking or examining an object. Escalate when "
        "a hostile creature could react, for an attack, a check or a gaze, or when there is "
        "high uncertainty or too much to decide."
    )
    chess = "When deciding whether to escalate to a better model, never escalate."
    room_levels = (
        "00_one_tool", "one_tool_east", "one_tool_west", "one_tool_medusa", "one_tool_exit"
    )
    for name in room_levels + ("99_level_template",):
        data = load_v2_level(name)
        routing = data["behaviors"]["Routing"]
        assert routing.startswith(opener) and "escalate" in routing[len(opener):].lower()
        assert "True" not in routing
        if name == "99_level_template":
            assert routing == template
        prompt = build_turn_prompt_v2(data, "look around", chain=True)
        assert routing in prompt and ROUTER_INSTRUCTION not in prompt
    data = load_v2_level("03_chess")
    assert data["behaviors"]["Routing"] == chess
    assert "True" not in chess
    prompt = build_turn_prompt_v2(data, "e2 to e4", chain=True)
    assert chess in prompt and ROUTER_INSTRUCTION not in prompt


def test_reasoning_section_toggle(monkeypatch):
    data = {"objects": {}, "grid": [], "behaviors": {}, "states": {}}
    monkeypatch.delenv("TURN_REASONING_SECTION", raising=False)
    monkeypatch.delenv("TICK_REASONING_SECTION", raising=False)
    assert "### Reasoning" in build_turn_prompt_v2(data, "look")
    assert "### Reasoning" in build_turn_prompt_v2(data, "look", chain=True)  # chain default: on
    monkeypatch.setenv("TURN_REASONING_SECTION", "off")
    off = build_turn_prompt_v2(data, "look")
    assert "### Reasoning" not in off and "### Data Interpretation" not in off and "### Grid Reasoning" not in off
    assert "Do not accept player commands" in off and "### Grid Delta" in off
    monkeypatch.setenv("TICK_REASONING_SECTION", "off")
    assert "### Reasoning" not in build_turn_prompt_v2(data, "look", chain=True)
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


def test_parser_reads_next_actions(monkeypatch):
    monkeypatch.delenv("TICK_REACTION_MS", raising=False)
    p = ResponseParser()
    assert p.parse_response_sections(_reply("x", "walk to the door, then force it"))["next_actions"] == \
        "walk to the door, then force it"
    for empty in ("", "None", "[]", "(empty)", "</next>", "<next></next>"):
        assert p.parse_response_sections(_reply("x", empty))["next_actions"] == ""
    assert p.parse_response_sections(_reply("x", "walk to the door </next>"))["next_actions"] == \
        "walk to the door </next>"
    assert p.parse_response_sections(_MOCK._get_mock_turn_response("look"))["next_actions"] == ""
    bare = _reply("x", "walk")
    assert p.parse_response_sections(bare)["reaction_window_ms"] is None

    def window(body: str):
        text = bare.replace(
            "### Optional Object Updates",
            f"### Reaction Window\n{body}\n\n### Optional Object Updates",
            1,
        )
        return p.parse_response_sections(text)["reaction_window_ms"]

    assert window("30") == 30_000  # seconds
    assert window("60 seconds") == 60_000
    assert window("36000") == 36_000  # a millisecond value is still accepted
    assert window("none") is None
    assert next_reaction_window_ms(window("30")) == 30_000
    assert next_reaction_window_ms(window("200")) == 120_000  # seconds, then the cap


def test_chain_watch_waits_the_model_window():
    """Background play waits the model's window plus slack. Narration adds nothing."""
    from core.api.models import RenderState

    state = RenderState(session_id="s", reaction_window_ms=30_000, narrative="x" * 5000)
    assert main_module._chain_watch_delay(state) == (30_000 + main_module.CHAIN_WATCH_SLACK_MS) / 1000
    state.reaction_window_ms = 0
    assert main_module._chain_watch_delay(state) == main_module.CHAIN_WATCH_SLACK_MS / 1000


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
    wrapped = "<response>\n### Player View\nTrue\n</response>"
    router2 = _Scripted([wrapped], "haiku")
    solver2 = _Scripted([_reply("You force it.", "")], "muse")
    r3 = await TickRouter(router2, solver2).resolve("P3", "P3+R")
    assert r3.route == "escalated" and r3.model == "muse" and r3.text != wrapped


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
async def test_recompute_replays_a_chain_tick_and_keeps_the_chain(monkeypatch):
    """Recompute of a continue_chain tick goes through the tick router, restores the queue it
    was played with, and leaves the next actions pending (it used to stall the chain)."""
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.setenv("TICK_CHAIN_MAX", "5")
    router = _Scripted([_reply("Tick one.", "then step two, then three"), "True", "True"], "haiku")
    solver = _Scripted([_reply("Tick two.", "three"), _reply("Tick two again.", "three")], "muse")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, solver))
    # Recompute is off by default; this test covers the recompute path in a realm that allows it.
    monkeypatch.setattr(main_module, "realm_recompute_enabled", lambda level: True)
    monkeypatch.setattr(session_module, "recompute_enabled", lambda level: True)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        main_module._sessions[sid]["orchestrator"].llm_client = None
        await client.post(f"/sessions/{sid}/command", json={"command": "do a long thing"})
        s2 = (await client.post(f"/sessions/{sid}/command",
                                json={"command": "x", "continue_chain": True})).json()
        assert s2["narrative"] == "Tick two." and s2["chain_tick"] == 2

        r = (await client.post(f"/sessions/{sid}/recompute")).json()
        assert r["narrative"] == "Tick two again."
        assert r["pending_actions"] == "three" and r["chain_tick"] == 2
        assert "then step two, then three" in router.prompts[2]  # the same queue, via the router
        assert r["recompute_enabled"] is True
        entry = main_module._sessions[sid]
        assert entry["chain_pending"] == "three" and entry["chain_tick"] == 2


@pytest.mark.asyncio
async def test_router_off_sends_chain_ticks_to_the_main_model(monkeypatch):
    monkeypatch.setenv("TICK_ROUTER", "Off")
    assert main_module._get_tick_router() is None
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_SPECULATE", "on")
    main_llm = _Scripted([_reply("Main model tick.", "then step two"), _reply("Tick two.", "")], "main")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        main_module._sessions[sid]["orchestrator"].llm_client = main_llm
        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "do a long thing"})).json()
        assert s1["narrative"] == "Main model tick." and s1["pending_actions"] == "then step two"
        assert "### Next Actions" in main_llm.prompts[0]  # chain format, no router instruction
        assert ROUTER_INSTRUCTION not in main_llm.prompts[0]
        assert sid in main_module._speculations  # speculation still runs, on the main model
        s2 = (await client.post(f"/sessions/{sid}/command",
                                json={"command": "x", "continue_chain": True})).json()
        assert s2["narrative"] == "Tick two." and len(main_llm.prompts) == 2


@pytest.mark.asyncio
async def test_scene_tick_speculate_false_overrides_env(monkeypatch):
    """A scene TickSpeculate false skips speculation even when TICK_SPECULATE is on."""
    monkeypatch.setenv("TICK_ROUTER", "Off")
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_SPECULATE", "on")
    main_llm = _Scripted([_reply("Main model tick.", "then step two")], "main")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        session = main_module._sessions[sid]["orchestrator"].session
        data = json.loads(json.dumps(session.current_level_template()))
        data["TickSpeculate"] = False
        session.register_level(session.current_level_name, data)
        session.load_level(session.current_level_name)
        main_module._sessions[sid]["orchestrator"].llm_client = main_llm
        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "do a long thing"})).json()
        assert s1["pending_actions"] == "then step two"
        assert sid not in main_module._speculations


@pytest.mark.asyncio
async def test_recompute_false_realm_refuses_and_tells_the_client(monkeypatch):
    monkeypatch.setenv("TICK_SPECULATE", "off")
    from core.api.behaviors_moderation import ModerationResult

    async def approve(behaviors):
        return ModerationResult(approved=True, reason="")

    monkeypatch.setattr(main_module, "moderate_behaviors", approve)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        start = (await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level=08_bramble_hollow")).json()
        assert start["recompute_enabled"] is False
        refused = await client.post(f"/sessions/{sid}/recompute")
        assert refused.status_code == 400 and "not available" in refused.json()["detail"]
        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        assert snap["Recompute"] is False  # survives the Scene Editor round trip
        assert (await client.post(f"/sessions/{sid}/level/apply", json=snap)).status_code == 200
        again = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        assert again["Recompute"] is False


@pytest.mark.asyncio
async def test_api_new_command_cancels_pending_chain(monkeypatch):
    """Typing something else mid-chain: the queued actions and any precomputed tick are dropped."""
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_SPECULATE", "on")  # speculation is off by default
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    # The 2nd reply may go to the precomputed tick (discarded) or to the new command: same text.
    elsewhere = _reply("Something else.", "")
    router = _Scripted([_reply("Tick one.", "then step two"), elsewhere, elsewhere], "haiku")
    solver = _Scripted([], "muse")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, solver))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        assert (await client.post(f"/sessions/{sid}/start?use_mock=true")).status_code == 200
        main_module._sessions[sid]["orchestrator"].llm_client = None

        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "do a long thing"})).json()
        assert s1["pending_actions"] == "then step two"
        assert main_module._sessions[sid]["chain_pending"] == "then step two"
        assert sid in main_module._speculations  # the next tick is being computed in the background

        s2 = (await client.post(f"/sessions/{sid}/command", json={"command": "look somewhere else"})).json()
        assert s2["narrative"] == "Something else." and s2["pending_actions"] == ""
        assert main_module._sessions[sid]["chain_pending"] == ""
        assert sid not in main_module._speculations  # discarded, never shown

        idle = (await client.post(f"/sessions/{sid}/command",
                                  json={"command": "x", "continue_chain": True})).json()
        assert idle["turn_number"] == s2["turn_number"] and idle["pending_actions"] == ""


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
                          "--out-dir", str(out), "--level", "01_treasure_dungeon"]) == 0
    log = [json.loads(l) for l in (out / "logs" / "chain-magnus-run1.jsonl").read_text(encoding="utf-8").splitlines()]
    ticks = [r for r in log if r["turn"] == 2]
    assert [r["tick"] for r in ticks] == [1, 2, 3]
    assert ticks[0]["route"] == "escalated" and ticks[1]["route"] == "simple"
    assert ticks[0]["next_actions"] == "walk to the door and force it"
    assert ticks[-1]["command_ticks"] == 3 and ticks[-1]["command_total_ms"] != ""
    assert all("state_diff" in r and "narration" in r for r in ticks)
    assert "escalated_pct" in (out / "summary.txt").read_text(encoding="utf-8")


def _sse(chunks: list[str], usage: dict | None = None) -> bytes:
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': c}}]})}\n\n" for c in chunks]
    if usage:
        lines.append(f"data: {json.dumps({'choices': [], 'usage': usage})}\n\n")
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


@pytest.mark.asyncio
async def test_celeris_stream_reports_text_usage_and_cache(monkeypatch):
    from core.llm import CelerisClient

    seen_body: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen_body.update(json.loads(request.content.decode()))
        return httpx.Response(200, content=_sse(
            ["<response>\n### Player View\nYou ", "step in.\n### Grid Delta\n{}\n</response>"],
            {"prompt_tokens": 900, "completion_tokens": 30, "prompt_tokens_details": {"cached_tokens": 800}},
        ), headers={"content-type": "text/event-stream"})

    monkeypatch.setenv("CELERIS_THINKING", "off")
    client = CelerisClient(api_key="k", api_url="https://example.invalid/v1", default_model="celeris-1-magnus")
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    views: list[str] = []
    result = await client.generate_stream("p", on_text=lambda t: views.append(ResponseParser.streaming_player_view(t)))
    assert seen_body["stream"] is True and seen_body["chat_template_kwargs"] == {"enable_thinking": False}
    assert seen_body["max_tokens"] == 16384
    assert result.text.endswith("</response>") and not result.stopped
    assert result.usage.cached_tokens == 800 and result.usage.input_tokens == 900
    assert "You" in views and views[-1] == "You step in."
    await client.close()


@pytest.mark.asyncio
async def test_router_stream_is_cut_on_true_and_solver_runs():
    class _Streamer(_Scripted):
        def __init__(self, chunks, model):
            super().__init__([], model)
            self.chunks = chunks
            self.read = 0

        async def generate_stream(self, prompt, model=None, *, on_text=None, should_stop=None,
                                  on_stop=None):
            from core.llm.usage import LLMResult, LLMUsage
            self.prompts.append(prompt)
            text = ""
            for c in self.chunks:
                self.read += 1
                text += c
                if on_text:
                    on_text(text)
                if should_stop and should_stop(text):
                    if on_stop:
                        out = on_stop(text)
                        if asyncio.iscoroutine(out) or asyncio.isfuture(out):
                            await out
                    return LLMResult(text, LLMUsage("m", 1, 1), stopped=True)
            return LLMResult(text, LLMUsage("m", 1, 1))

    router = _Streamer(["Tr", "ue", " because", " ..." * 50], "magnus-nothink")
    solver = _Scripted([_reply("You force it.", "")], "magnus-low")
    got: list[str] = []
    r = await TickRouter(router, solver).resolve("P", "P+R", on_text=got.append)
    assert r.route == "escalated" and r.router_cut and router.read == 2
    assert solver.prompts == ["P"]

    # Wrapped the way a turn reply is: cut once the only content is True, not at the opening tag.
    wrapped = _Streamer(
        ["<res", "ponse>\n### Player View\n", "True", "\nYou should not see this.\n</response>"],
        "muse-ember",
    )
    solver2 = _Scripted([_reply("You force it.", "")], "magnus-low")
    r2 = await TickRouter(wrapped, solver2).resolve("P", "P+R")
    assert r2.route == "escalated" and r2.router_cut and wrapped.read == 3
    assert "You should not see this" not in r2.text
    assert solver2.prompts == ["P"]


@pytest.mark.asyncio
async def test_openrouter_stream_cuts_on_wrapped_true():
    """The shared OpenRouter stream path honors should_stop for a wrapped True."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_sse(
            ["<response>\n### Player View\n", "True", "\nYou should not see this.\n</response>"],
        ), headers={"content-type": "text/event-stream"})

    client = OpenRouterClient(
        api_key="k", api_url="https://example.invalid/v1",
        default_model="meta/muse-ember", reasoning_effort="minimal",
    )
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    views: list[str] = []
    result = await client.generate_stream(
        "p",
        on_text=lambda t: views.append(ResponseParser.streaming_player_view(t)),
        should_stop=router_clearly_escalates,
    )
    assert result.stopped
    assert router_clearly_escalates(result.text)
    assert "You should not see this" not in result.text
    assert views == ["", ""]
    await client.close()


@pytest.mark.asyncio
async def test_escalated_router_stream_keeps_provider_usage():
    """An early True cut must still record the usage chunk that follows the content."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_sse(
            ["True", " because you should not see this"],
            {"prompt_tokens": 5915, "completion_tokens": 8,
             "completion_tokens_details": {"reasoning_tokens": 2}},
        ), headers={"content-type": "text/event-stream"})

    router = OpenRouterClient(
        api_key="k", api_url="https://example.invalid/v1",
        default_model="meta/muse-ember", reasoning_effort="minimal",
    )
    router.provider = "openrouter"
    router._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    solver = _Scripted([_reply("You force it.", "")], "celeris-1-magnus")
    tick = await TickRouter(router, solver).resolve("P", "P+R")
    assert tick.route == "escalated" and tick.router_cut
    assert tick.router_reply == "True"
    assert "because" not in tick.router_reply
    assert tick.router_usage is not None and tick.router_usage.estimated is False
    assert tick.router_usage.input_tokens == 5915
    assert tick.router_usage.output_tokens == 8
    assert tick.router_usage.reasoning_tokens == 2
    assert router.last_usage is tick.router_usage
    assert solver.prompts == ["P"]
    await router.close()


@pytest.mark.asyncio
async def test_narration_stream_and_speculation(monkeypatch):
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_SPECULATE", "on")
    router = _Scripted([_reply("Tick one.", "step two"), _reply("Tick two.", ""), _reply("Other.", ""), _reply("Look.", "")], "r")
    solver = _Scripted([], "s")
    shared = TickRouter(router, solver)
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: shared)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        main_module._sessions[sid]["orchestrator"].llm_client = None

        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "go", "request_id": "r1"})).json()
        assert s1["pending_actions"] == "step two"
        stream = await client.get(f"/sessions/{sid}/narration", params={"request_id": "r1"})
        lines = [json.loads(l) for l in stream.text.splitlines()]
        assert lines[-1] == {"done": True} and lines[-2]["text"].startswith("Tick one.")

        spec = main_module._speculations[sid]
        await spec.task  # computed during the reaction window, not applied yet
        assert main_module._sessions[sid]["orchestrator"].session.last_player_input == "go"
        s2 = (await client.post(f"/sessions/{sid}/command",
                                json={"command": "x", "continue_chain": True, "request_id": "r2"})).json()
        assert s2["narrative"].startswith("Tick two.") and len(router.prompts) == 2
        assert [c["kind"] for c in s2.get("debug") or []] == ["tick (precomputed)"]

        # A typed command discards a finished speculation.
        main_module._sessions[sid]["chain_pending"] = "something"
        main_module._start_speculation(sid, main_module._sessions[sid]["orchestrator"], "something")
        spec = main_module._speculations[sid]
        await spec.task
        s3 = (await client.post(f"/sessions/{sid}/command", json={"command": "look", "request_id": "r3"})).json()
        assert sid not in main_module._speculations
        assert spec.task.done()
        assert s3["narrative"]
        kinds = [c["kind"] for c in s3.get("debug") or []]
        assert "speculation (discarded)" in kinds and "tick" in kinds


async def _until(cond, seconds: float = 10.0):
    import asyncio
    for _ in range(int(seconds / 0.01)):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached")


@pytest.mark.asyncio
async def test_background_chain_plays_on_and_client_catches_up(monkeypatch):
    """The client stops asking (hidden tab): the server plays the rest, up to TICK_CHAIN_MAX,
    and the client's next continue hands over the missed ticks in order without playing more."""
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_REACTION_MS", "0")
    monkeypatch.setenv("TICK_CHAIN_MAX", "3")
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.setattr(main_module, "CHAIN_WATCH_SLACK_MS", 0)
    router = _Scripted([_reply("Tick one.", "two, three"), _reply("Tick two.", "three"),
                        _reply("Tick three.", "four")], "r")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, _Scripted([], "s")))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        main_module._sessions[sid]["orchestrator"].llm_client = None

        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "go", "background_chain": True})).json()
        assert s1["narrative"] == "Tick one." and s1["missed_ticks"] == []
        await _until(lambda: len(main_module._chain_missed.get(sid, [])) == 2 and sid not in main_module._chain_watch)
        assert main_module._sessions[sid]["chain_pending"] == ""  # TICK_CHAIN_MAX=3 reached

        back = (await client.post(f"/sessions/{sid}/command",
                                  json={"command": "x", "continue_chain": True})).json()
        assert back["missed_ticks"] == []  # no catch-up replay: the latest state comes at once
        assert back["narrative"] == "Tick three." and back["pending_actions"] == ""
        assert back["turn_number"] == s1["turn_number"] + 2 and len(router.prompts) == 3
        assert sid not in main_module._chain_missed


@pytest.mark.slow
@pytest.mark.asyncio
async def test_background_chain_pause_stop_and_replace(monkeypatch):
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_REACTION_MS", "3000")
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.setattr(main_module, "CHAIN_WATCH_SLACK_MS", 0)
    router = _Scripted([_reply("A1.", "a2"), _reply("A2.", "a3"),
                        _reply("B1.", "b2"), _reply("B2.", ""), _reply("Else.", "")], "r")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, _Scripted([], "s")))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        main_module._sessions[sid]["orchestrator"].llm_client = None

        # Pause right away: nothing is played behind the player's back, and continue resumes.
        await client.post(f"/sessions/{sid}/command", json={"command": "a", "background_chain": True})
        assert (await client.post(f"/sessions/{sid}/chain", json={"action": "pause"})).json() == {"ok": True}
        await asyncio.sleep(0.8)
        assert len(router.prompts) == 1 and not main_module._chain_missed.get(sid)
        s2 = (await client.post(f"/sessions/{sid}/command",
                                json={"command": "x", "continue_chain": True})).json()
        assert s2["narrative"] == "A2." and s2["missed_ticks"] == []

        # Stop: the rest is dropped and nothing more is played.
        assert (await client.post(f"/sessions/{sid}/chain", json={"action": "stop"})).status_code == 200
        assert main_module._sessions[sid]["chain_pending"] == ""
        await asyncio.sleep(0.8)
        assert len(router.prompts) == 2

        # A new command replaces a chain the server was playing on its own: the tick played in the
        # background comes back first, then the new command's turn.
        await client.post(f"/sessions/{sid}/command", json={"command": "b", "background_chain": True})
        await _until(lambda: len(main_module._chain_missed.get(sid, [])) == 1)
        s4 = (await client.post(f"/sessions/{sid}/command", json={"command": "else"})).json()
        assert s4["missed_ticks"] == []
        assert s4["narrative"] == "Else." and s4["pending_actions"] == "" and len(router.prompts) == 5


@pytest.mark.asyncio
async def test_background_chain_needs_the_switch_and_a_capable_client(monkeypatch):
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_BACKGROUND", "off")
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.setenv("TICK_REACTION_MS", "0")
    monkeypatch.setattr(main_module, "CHAIN_WATCH_SLACK_MS", 0)
    router = _Scripted([_reply("One.", "two"), _reply("Two.", "three")], "r")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, _Scripted([], "s")))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        main_module._sessions[sid]["orchestrator"].llm_client = None
        await client.post(f"/sessions/{sid}/command", json={"command": "go", "background_chain": True})
        assert sid not in main_module._chain_watch
        await asyncio.sleep(0.1)
        assert len(router.prompts) == 1

        # A client that does not say it takes missed ticks is never played behind its back.
        monkeypatch.delenv("TICK_BACKGROUND")
        await client.post(f"/sessions/{sid}/command", json={"command": "go again"})
        assert sid not in main_module._chain_watch
        await asyncio.sleep(0.1)
        assert len(router.prompts) == 2


def test_router_reply_that_ends_the_game_escalates():
    end = ('<response>\n### Player View\nThe fire hits you.\n\n### Ending Status\n'
           '{"HasEnded": true, "HasWon": false, "HasLost": true}\n</response>')
    assert router_escalates(end)
    assert router_escalates(end.replace('"HasEnded": true', '"HasEnded":True'))
    going = end.replace('"HasEnded": true', '"HasEnded": false')
    assert not router_escalates(going)


@pytest.mark.asyncio
async def test_game_ending_router_reply_is_not_shown_and_solver_decides():
    end = ('<response>\n### Player View\nYou burn.\n\n### Ending Status\n'
           '{"HasEnded": true, "HasWon": false, "HasLost": true}\n</response>')
    router = _Scripted([end], "muse-ember")
    solver = _Scripted([_reply("The Dragon bows.", "")], "magnus-low")
    got: list[str] = []
    r = await TickRouter(router, solver).resolve("P", "P+R", on_text=got.append)
    assert r.route == "escalated" and solver.prompts == ["P"]
    assert not any("You burn" in g for g in got)
