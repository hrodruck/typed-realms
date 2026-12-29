from core.api import persistent_runtime as pw
from core.engine import GameSession, TurnOrchestrator
from core.levels import LevelRepository
from core.persistence.world_store import get_world_store
from core.prompts import world_clock
from tests.test_arrival import _Scripted, _turn


def test_world_tick_math(monkeypatch):
    monkeypatch.delenv("WORLD_TICK_SECONDS", raising=False)
    assert world_clock.world_tick(1000, 1000) == 0
    assert world_clock.world_tick(1000, 1019.9) == 0
    assert world_clock.world_tick(1000, 1120) == 6
    monkeypatch.setenv("WORLD_TICK_SECONDS", "10")
    assert world_clock.world_tick(1000, 1120) == 12


async def test_dormant_room_catch_up_prompts(monkeypatch):
    monkeypatch.delenv("WORLD_TICK_SECONDS", raising=False)
    monkeypatch.setenv("PROMPT_AS_CODE", "off")
    repo = LevelRepository("levels")
    store = get_world_store()

    def make(sid):
        s = GameSession(repo)
        return {"session": s, "orchestrator": TurnOrchestrator(s, llm_client=None, session_id=sid)}

    room = pw.ensure_room(world_id="oakhaven", room_id="10_oakhaven_square", repo=repo, make_entry=make)
    created = store.get_world("oakhaven")["created_at"]
    monkeypatch.setattr(world_clock.time, "time", lambda: created + 1000)
    assert "This room sat empty" not in room["session"].build_initial_prompt()

    gap = ("This room sat empty from world tick 5 to 50 (about 15 minutes). "
           "Before anything else, bring the room up to date for that time.")
    for event in (False, True):
        pw.hibernate_empty_room("oakhaven", "10_oakhaven_square")
        store.mark_room_empty("oakhaven", "10_oakhaven_square", when=created + 100)
        room = pw.ensure_room(world_id="oakhaven", room_id="10_oakhaven_square", repo=repo, make_entry=make)
        s = room["session"]
        o = room["orchestrator"]

        turn = s.build_turn_prompt("wait", chain=True)
        assert turn.index("- RandomData:") < turn.index("World tick: 50.")
        assert gap not in turn

        client = _Scripted([_turn("Time passes.")])
        monkeypatch.setattr(o, '_arrival_client_for_scene', lambda: client)
        o.arrival_client = client
        result = await o._arrive({}, True, "", previous_level_id="oakhaven_market",
                                 shared_room=True, event=event)
        assert result["ok"]
        prompt = client.prompts[0]
        assert "World tick: 50." in prompt
        assert "### ARRIVAL\n" + gap in prompt
        assert s.world_clock["empty_since"] is None
        assert "This room sat empty" not in s.build_initial_prompt()

    short = {"created_at": created, "empty_since": created + 1000}
    assert world_clock.clock_lines(short, arrival=True, now=created + 1001)[1] == ""
    short["empty_since"] = created + 995
    assert "(about 1 minutes)" in world_clock.clock_lines(short, arrival=True, now=created + 1005)[1]

    private = GameSession(repo)
    private.load_level("10_oakhaven_square")
    assert "World tick:" not in private.build_turn_prompt("wait")
    assert "World tick:" not in private.build_initial_prompt()
