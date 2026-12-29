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


def _clock_at(monkeypatch, created, tick):
    monkeypatch.setattr(world_clock.time, "time", lambda: created + tick * 20 + 1)


def test_reset_boundary_and_prompt_lines(monkeypatch):
    monkeypatch.delenv("WORLD_TICK_SECONDS", raising=False)
    assert world_clock.reset_boundary(359, 360) == 0
    assert world_clock.reset_boundary(360, 360) == 360
    assert world_clock.reset_boundary(800, 360) == 720
    assert world_clock.reset_boundary(800, None) == 0
    created = 1000.0
    base = {"created_at": created, "reset_ticks": 360}
    assert world_clock.clock_lines(base, now=created + 349 * 20)[0] == "World tick: 349."
    assert world_clock.clock_lines(base, now=created + 350 * 20)[0] == "World tick: 350.\nA new day dawns soon."
    assert world_clock.clock_lines(base, now=created + 359 * 20)[0].endswith("A new day dawns soon.")
    after = dict(base, new_day_pending=True)
    assert world_clock.clock_lines(after, now=created + 360 * 20)[0] == "World tick: 360.\nA new day began."
    assert "dawns" not in world_clock.clock_lines({"created_at": created}, now=created + 355 * 20)[0]
    # Catch-up only covers time since the reset.
    gap = dict(base, empty_since=created + 100 * 20, reset_boundary=360)
    line = world_clock.clock_lines(gap, arrival=True, now=created + 400 * 20)[1]
    assert "from world tick 360 to 400" in line
    line = world_clock.clock_lines(dict(gap, reset_boundary=0), arrival=True, now=created + 400 * 20)[1]
    assert "from world tick 100 to 400" in line


def test_timed_reset_restores_room_and_keeps_characters(monkeypatch):
    import copy
    monkeypatch.delenv("WORLD_TICK_SECONDS", raising=False)
    monkeypatch.setenv("PROMPT_AS_CODE", "off")
    repo = LevelRepository("levels")
    store = get_world_store()

    def make(sid):
        s = GameSession(repo)
        return {"session": s, "orchestrator": TurnOrchestrator(s, llm_client=None, session_id=sid)}

    room = pw.ensure_room(world_id="oakhaven", room_id="10_oakhaven_square", repo=repo, make_entry=make)
    s = room["session"]
    created = store.get_world("oakhaven")["created_at"]
    template_objects = copy.deepcopy(repo.get_level("10_oakhaven_square")["Objects"])
    template_grid = copy.deepcopy(repo.get_level("10_oakhaven_square")["Grid"])

    # A player stands in the square with their own state and inventory.
    body = {"z_index": 500, "in_grid": True, "state": "ControlledBy: Ann; soaked and tired", "sprite_description": "wet cloak"}
    s.current_objects["Ann"] = body
    s.current_states["Ann"] = body["state"]
    s.current_objects["Ann_Inventory"] = {"z_index": 0, "in_grid": False, "state": '["rope"]', "sprite_description": ""}
    spot = next((y, x) for y, row in enumerate(s.current_grid) for x, c in enumerate(row) if c)
    pw.place_body_on_authored_tile(s, "Ann", spot) if hasattr(pw, "place_body_on_authored_tile") else None
    from core.api.persistent_world import place_body_on_authored_tile
    place_body_on_authored_tile(s, "Ann", spot)
    # The town changed: an object state and the well moved away.
    victim = next(k for k in s.current_objects if k not in ("Ann", "Ann_Inventory", "Player_1"))
    s.current_objects[victim]["state"] = "wet and drying"
    s.current_states[victim] = "wet and drying"
    pw.checkpoint_room("oakhaven", "10_oakhaven_square", empty=False)

    _clock_at(monkeypatch, created, 355)
    turn = s.build_turn_prompt("wait", chain=True)
    assert "World tick: 355.\nA new day dawns soon." in turn
    assert s.current_objects[victim]["state"] == "wet and drying"

    _clock_at(monkeypatch, created, 361)
    turn = s.build_turn_prompt("wait", chain=True)
    assert "World tick: 361.\nA new day began." in turn
    assert "dawns" not in turn
    assert s.current_objects[victim] == template_objects[victim]
    assert s.current_objects["Ann"] == body
    assert s.current_objects["Ann_Inventory"]["state"] == '["rope"]'
    from core.api.persistent_world import body_tile
    assert body_tile(s.current_grid, "Ann") == spot
    assert "Player_1" not in s.current_objects

    # The new-day line shows once: cleared when the turn is applied.
    s.world_clock["new_day_pending"] = False
    assert "A new day began." not in s.build_turn_prompt("wait", chain=True)

    # Dormant room: hibernate, pass another boundary, reload -> reset before anything else.
    pw.hibernate_empty_room("oakhaven", "10_oakhaven_square")
    store.mark_room_empty("oakhaven", "10_oakhaven_square", when=created + 370 * 20)
    room = pw.ensure_room(world_id="oakhaven", room_id="10_oakhaven_square", repo=repo, make_entry=make)
    s = room["session"]
    s.current_objects[victim]["state"] = "burned"
    pw.checkpoint_room("oakhaven", "10_oakhaven_square", empty=True)
    pw.hibernate_empty_room("oakhaven", "10_oakhaven_square")
    _clock_at(monkeypatch, created, 730)
    room = pw.ensure_room(world_id="oakhaven", room_id="10_oakhaven_square", repo=repo, make_entry=make)
    s = room["session"]
    prompt = s.build_initial_prompt()
    assert s.current_objects[victim] == template_objects[victim]
    assert "A new day began." in prompt


def test_rooms_without_reset_ticks_never_reset(monkeypatch):
    monkeypatch.delenv("WORLD_TICK_SECONDS", raising=False)
    repo = LevelRepository("levels")
    assert pw._reset_ticks_for(repo, "10_oakhaven_square") == 360
    s = GameSession(repo)
    s.world_clock = {"created_at": 0.0, "world_id": "x", "room_id": "y", "reset_ticks": None}
    monkeypatch.setattr(world_clock.time, "time", lambda: 5000 * 20)
    assert pw.check_timed_reset(s) is False
    assert "dawns" not in world_clock.clock_lines(s.world_clock)[0]
