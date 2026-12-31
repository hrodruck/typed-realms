import json
from pathlib import Path

from core.engine.timeline import TimelineConfig, TimelineEvent, TimelineWorld
from core.prompts.timeline_prompt import build_timeline_prompt

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"


def _world():
    w = TimelineWorld(TimelineConfig())
    g = [["Floor" for _ in range(4)] for _ in range(4)]
    g[1][1] = "Floor;PlayerBody"
    g[2][2] = "Floor;Rat"
    w.add_room(
        "12_timeline",
        objects={
            "PlayerBody": {"z_index": 500, "in_grid": True, "state": "Healthy (15/15)"},
            "PlayerBody_2": {"z_index": 500, "in_grid": True, "state": "Healthy (15/15)"},
            "Rat": {"z_index": 350, "in_grid": True, "state": "scurrying"},
        },
        grid=g,
        behaviors=json.dumps({"General": "test", "Serum": "One dose restores flesh."}),
        players={"PlayerBody", "PlayerBody_2"},
    )
    w.add_room(
        "timeline_medusa",
        objects={"Medusa": {"z_index": 400, "in_grid": True, "state": "alive"}},
        grid=[["Floor" for _ in range(4)] for _ in range(4)],
        behaviors=json.dumps({"General": "test"}),
        players=set(),
    )
    w.rooms["12_timeline"].prefilled = True
    w.rooms["12_timeline"].horizon_until = 12.0
    return w


def test_compact_events_include_full_deltas_and_prompt_gaps():
    w = _world()
    room = w.rooms["12_timeline"]
    room.schedule = [
        TimelineEvent(
            id="r_fut",
            at=4.0,
            kind="intent",
            actor="Rat",
            grid_delta={"2,2": "Floor", "2,3": "Floor;Rat"},
            object_updates={"Rat": {"state": "fleeing"}},
        )
    ]
    w.enqueue_command("12_timeline", "PlayerBody", "chase rat", send_time=0.0)
    ctx = w.start_call("12_timeline", "player_fast", target_actor="PlayerBody")
    prompt = build_timeline_prompt(ctx)

    assert '"grid_delta": {"2,2": "Floor", "2,3": "Floor;Rat"}' in prompt
    assert '"object_updates": {"Rat": {"state": "fleeing"}}' in prompt
    assert "grid_cells_changed" not in prompt
    assert '"HasEnded" is true only when the whole game ends' in prompt
    assert 'Use either "NewLevel" or "cross_room" for a move, not both.' in prompt
    assert "All times are absolute seconds on one clock shared by all rooms" in prompt
    assert "CALL MODE: PLAYER_FAST" in prompt


def test_fast_player_calls_multiplayer_and_followup():
    w = _world()
    room = w.rooms["12_timeline"]
    room.schedule = [
        TimelineEvent(id="rat1", at=2.0, kind="intent", actor="Rat", grid_delta={"2,2": "Floor", "2,3": "Floor;Rat"}),
        TimelineEvent(id="rat2", at=5.0, kind="intent", actor="Rat", grid_delta={"2,3": "Floor", "2,2": "Floor;Rat"}),
    ]
    w.enqueue_command("12_timeline", "PlayerBody", "chase rat", send_time=0.0)
    w.enqueue_command("12_timeline", "PlayerBody_2", "step east", send_time=0.0)

    picks = w.pick_next_fast_calls()
    assert picks == [("12_timeline", "PlayerBody"), ("12_timeline", "PlayerBody_2")]

    ctx1 = w.start_call("12_timeline", "player_fast", target_actor="PlayerBody")
    ctx2 = w.start_call("12_timeline", "player_fast", target_actor="PlayerBody_2")
    assert ctx1.cutoff == 1.5 and ctx2.cutoff == 1.5
    assert ctx1.profile.max_completion_tokens == 3000
    assert w.pick_next_fast_calls() == []
    # Room-wide reacting starts in parallel with both fast calls and gets the same commands.
    assert w.pick_next_call() == ("12_timeline", "reacting")
    ctx_react = w.start_call("12_timeline", "reacting")
    assert ctx_react.cutoff == 4.5
    assert ctx_react.profile.reasoning_effort == "medium"
    assert ctx_react.profile.max_completion_tokens == 12000
    assert sorted(ctx_react.excluded_actors) == ["PlayerBody", "PlayerBody_2"]
    react_prompt = build_timeline_prompt(ctx_react)
    assert "do not write events for PlayerBody, PlayerBody_2" in react_prompt
    assert "Continue any unfinished player order." in react_prompt
    assert "Latest Player Commands" in react_prompt

    # Accidental event for another actor inside player_fast is ignored.
    w.complete_call(
        ctx1.call,
        [
            TimelineEvent(id="p1", at=1.5, kind="intent", actor="PlayerBody"),
            TimelineEvent(id="bad_rat", at=2.0, kind="intent", actor="Rat"),
        ],
        horizon_until=ctx1.horizon_target,
        returned_at=0.8,
    )
    w.complete_call(
        ctx2.call,
        [TimelineEvent(id="p2", at=1.6, kind="intent", actor="PlayerBody_2")],
        horizon_until=ctx2.horizon_target,
        returned_at=0.9,
    )
    # Any player event returned by the parallel reacting call is dropped by actor key.
    res_react = w.complete_call(
        ctx_react.call,
        [
            TimelineEvent(id="bad_p1", at=4.5, kind="intent", actor="PlayerBody"),
            TimelineEvent(id="rat3", at=4.5, kind="intent", actor="Rat"),
        ],
        horizon_until=ctx_react.horizon_target,
        returned_at=2.0,
    )
    assert res_react.dropped_excluded_events == 1
    assert [e.id for e in room.schedule] == ["p1", "p2", "rat1", "rat3"]


def test_persistency_keys_carry_behaviors_between_rooms():
    w = _world()
    room = w.rooms["12_timeline"]
    room.schedule = [
        TimelineEvent(
            id="move_out",
            at=1.0,
            kind="consequence",
            actor="PlayerBody",
            ending_status={
                "HasEnded": False,
                "NewLevel": "timeline_medusa",
                "PersistencyKeys": ["PlayerBody", "Serum"],
                "MessageToNewLevel": "entered from north",
            },
        )
    ]
    w.advance_to(1.0)
    assert w.pick_next_call() == ("timeline_medusa", "reacting")
    ctx = w.start_call("timeline_medusa", "reacting")
    dest_behaviors = json.loads(ctx.behaviors)
    assert dest_behaviors["Serum"] == "One dose restores flesh."
    assert "PlayerBody" in ctx.projected_objects


def test_timeline_levels_speeds_and_ongoing_orders_behavior():
    names = ["12_timeline", "timeline_medusa", "timeline_east", "timeline_west", "timeline_exit"]
    for name in names:
        d = json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))
        assert d["Behaviors"]["OngoingOrders"] == (
            "Record ongoing player orders in the character's state, and remove them when they finish or change."
        )
    d12 = json.loads((LEVELS_DIR / "12_timeline.json").read_text(encoding="utf-8"))
    assert "1.4 s per tile" in d12["Objects"]["PlayerBody"]["state"]
    assert "1.0 s per tile" in d12["Objects"]["Rat"]["state"]
