"""(prototype) Bramble Hollow: a one-room fight on a live clock (LiveClock / ReactionWindowMs / MaxTicks)."""

from __future__ import annotations

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.api.behaviors_validation import validate_behaviors_dict
from core.api.level_validation import validate_level_structure
from core.api.models import LevelApplyRequest
from core.engine.tick_chain import (
    LIVE_CLOCK_WAIT, TickRouter, live_clock, next_reaction_window_ms, reaction_window_ms,
    realm_max_ticks,
)
from core.levels import LevelRepository
from core.engine import TurnOrchestrator
from core.main import app

_MOCK = TurnOrchestrator.__new__(TurnOrchestrator)


def _reply(view: str, next_actions: str) -> str:
    body = _MOCK._get_mock_turn_response("look").replace("You wait and observe your surroundings.", view)
    return body.replace("### Optional Object Updates", f"### Next Actions\n{next_actions}\n\n### Optional Object Updates", 1)


class _Scripted:
    def __init__(self, replies: list[str], model: str):
        self.replies, self.prompts, self.default_model = list(replies), [], model

    async def generate(self, prompt: str, model=None) -> str:
        self.prompts.append(prompt)
        return self.replies.pop(0)

    async def close(self):
        pass

LEVEL = "08_bramble_hollow"


def test_loads_validates_and_keeps_the_clock_keys(level_repo: LevelRepository):
    data = level_repo.get_level(LEVEL)
    validate_behaviors_dict(data["Behaviors"])
    validate_level_structure(LevelApplyRequest(level_name=LEVEL, **data), require_name=True)
    assert {e["name"]: e for e in level_repo.list_catalog()}[LEVEL]["entrypoint"] is True
    assert live_clock(data) and data["ReactionWindowMs"] == 24000 and realm_max_ticks(data) == 30
    placed = [p.strip() for row in data["Grid"] for cell in row for p in cell.split(";")]
    assert all(p in data["Objects"] for p in placed)
    assert placed.count("Stag") == 1 and placed.count("PlayerBody") == 1
    assert "Concealment" in data["Behaviors"] and "Oak" not in data["Behaviors"]["Concealment"]
    assert "unless one is atop the other" in data["Behaviors"]["RigidBody"]
    assert "believes the player is" in data["Behaviors"]["StagStalking"]
    assert "toward its target" in data["Behaviors"]["StagTell"]
    assert "every touching tile that is not solid" in data["Behaviors"]["StagRear"]
    assert data["Objects"]["StagGoal"]["state"] == "a hollow red square marking a tile the Stag is about to hit"
    assert "charged over or slammed becomes trampled" in data["Behaviors"]["StagTrample"]
    assert "8 ticks after the tick in its state" in data["Behaviors"]["MossRegrowth"]
    assert data["Objects"]["TickCount"]["in_grid"] is False


def test_realm_keys_fall_back_to_env(monkeypatch):
    monkeypatch.setenv("TICK_REACTION_MS", "1200")
    monkeypatch.setenv("TICK_CHAIN_MAX", "4")
    assert not live_clock({}) and not live_clock({"LiveClock": "yes"}) and not live_clock(None)
    assert reaction_window_ms() == 1200 and realm_max_ticks(None) == 4
    # TICK_REACTION_MS is the only cap, and the window when the model sets none.
    # The realm's ReactionWindowMs is not a cap and not the fallback.
    assert next_reaction_window_ms(None) == 1200
    assert next_reaction_window_ms(36000) == 1200
    assert next_reaction_window_ms(500) == 500
    assert next_reaction_window_ms("nope") == 1200
    assert realm_max_ticks({"MaxTicks": True}) == 4


def test_reaction_window_cap_is_120_seconds(monkeypatch):
    monkeypatch.delenv("TICK_REACTION_MS", raising=False)
    assert reaction_window_ms() == 120_000
    assert next_reaction_window_ms(None) == 120_000
    assert next_reaction_window_ms(30_000) == 30_000
    assert next_reaction_window_ms(60_000) == 60_000
    assert next_reaction_window_ms(999_999) == 120_000
    monkeypatch.setenv("TICK_REACTION_MS", "999999")
    assert reaction_window_ms() == 120_000 and next_reaction_window_ms(None) == 120_000


@pytest.mark.asyncio
async def test_live_clock_keeps_ticking_until_the_cap(monkeypatch):
    monkeypatch.delenv("TICK_CHAIN", raising=False)  # a live-clock realm ticks even with chains off
    monkeypatch.delenv("TICK_REACTION_MS", raising=False)  # no model window: the 120s cap is used
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    router = _Scripted([_reply("You step.", ""), _reply("Antlers lower.", ""), _reply("Charge!", "")], "r")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, _Scripted([], "s")))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        start = (await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level={LEVEL}")).json()
        assert start["live_clock"] is True and start["pending_actions"] == ""  # no command, no ticks
        session = main_module._sessions[sid]["orchestrator"].session
        session._registered_levels[LEVEL] = {**session.current_level_template(), "MaxTicks": 3}
        main_module._sessions[sid]["orchestrator"].llm_client = None

        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "step left"})).json()
        assert s1["narrative"] == "You step." and s1["live_clock"] is True
        assert s1["pending_actions"] == LIVE_CLOCK_WAIT and s1["reaction_window_ms"] == 120_000
        # The client must not be able to pause the clock of this realm.
        assert (await client.post(f"/sessions/{sid}/chain", json={"action": "pause"})).json()["ignored"] == "live_clock"
        s2 = (await client.post(f"/sessions/{sid}/command", json={"command": "x", "continue_chain": True})).json()
        assert s2["narrative"] == "Antlers lower." and s2["pending_actions"] == LIVE_CLOCK_WAIT
        assert LIVE_CLOCK_WAIT in router.prompts[1]
        s3 = (await client.post(f"/sessions/{sid}/command", json={"command": "x", "continue_chain": True})).json()
        assert s3["narrative"] == "Charge!" and s3["pending_actions"] == ""  # MaxTicks 3 reached


@pytest.mark.asyncio
async def test_live_clock_keeps_queued_next_actions(monkeypatch):
    """A leftover command stays queued; empty continue plays it. Wait is only filled in when
    the tick leaves nothing queued."""
    monkeypatch.delenv("TICK_CHAIN", raising=False)
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    router = _Scripted([
        _reply("You step east.", "then hide behind the oak"),
        _reply("You hide.", ""),
    ], "r")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, _Scripted([], "s")))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level={LEVEL}")
        main_module._sessions[sid]["orchestrator"].llm_client = None

        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "east then hide"})).json()
        assert s1["narrative"] == "You step east."
        assert s1["pending_actions"] == "then hide behind the oak"
        assert s1["pending_actions"] != LIVE_CLOCK_WAIT

        s2 = (await client.post(f"/sessions/{sid}/command",
                                json={"command": "x", "continue_chain": True})).json()
        assert s2["narrative"] == "You hide."
        assert "then hide behind the oak" in router.prompts[1]
        assert s2["pending_actions"] == LIVE_CLOCK_WAIT


@pytest.mark.asyncio
async def test_other_realms_keep_the_old_chain(monkeypatch):
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setenv("TICK_REACTION_MS", "1500")
    router = _Scripted([_reply("Done.", "")], "r")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, _Scripted([], "s")))
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level=02_dont_wake_the_dragon")
        main_module._sessions[sid]["orchestrator"].llm_client = None
        s = (await client.post(f"/sessions/{sid}/command", json={"command": "look"})).json()
        assert s["pending_actions"] == "" and s["live_clock"] is False


@pytest.mark.asyncio
async def test_editor_snapshot_and_apply_keep_the_clock(monkeypatch):
    """Regression: opening a live-clock realm in the editor and applying it (snapshot -> apply)
    dropped LiveClock / ReactionWindowMs / MaxTicks, so the clock stopped after one command."""
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setenv("TICK_SPECULATE", "off")

    async def fake_moderate(_behaviors):
        from core.api.behaviors_moderation import ModerationResult
        return ModerationResult(approved=True, reason="")

    monkeypatch.setattr("core.main.moderate_behaviors", fake_moderate)
    router = _Scripted([_reply("You step.", "")], "r")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, _Scripted([], "s")))

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level={LEVEL}")
        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        assert snap["LiveClock"] is True and snap["ReactionWindowMs"] == 24000 and snap["MaxTicks"] == 30 and snap["EachVisit"]["Reset"] is True

        applied = await client.post(f"/sessions/{sid}/level/apply", json=snap)  # what the editor Save sends
        assert applied.status_code == 200, applied.text
        session = main_module._sessions[sid]["orchestrator"].session
        assert live_clock(session.current_level_template())
        again = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        assert again["LiveClock"] is True and again["MaxTicks"] == 30

        main_module._sessions[sid]["orchestrator"].llm_client = None
        s1 = (await client.post(f"/sessions/{sid}/command", json={"command": "step left"})).json()
        assert s1["live_clock"] is True and s1["pending_actions"] == LIVE_CLOCK_WAIT


@pytest.mark.asyncio
async def test_snapshot_of_a_normal_realm_has_no_clock_keys(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level=02_dont_wake_the_dragon")
        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        assert not ({"LiveClock", "ReactionWindowMs", "MaxTicks"} & set(snap))
