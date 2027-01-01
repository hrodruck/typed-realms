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
        behaviors=json.dumps({"General": "test"}),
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


def test_open_commands_stay_visible_until_done_commands_marks_them():
    w = _world()
    w.advance_to(3.0)
    cmd = w.enqueue_command("12_timeline", "PlayerBody", "summon crowbar, pry door, summon greatsword, go north", send_time=3.0)

    ctx_f = w.start_call("12_timeline", "player_fast", target_actor="PlayerBody")
    ctx_r = w.start_call("12_timeline", "reacting")
    w.complete_call(ctx_f.call, [TimelineEvent(id="p1", at=4.5, kind="intent", actor="PlayerBody", source_command_ids=[cmd.id]), TimelineEvent(id="p2", at=6.5, kind="intent", actor="PlayerBody", source_command_ids=[cmd.id])], horizon_until=ctx_f.horizon_target, returned_at=3.5)
    w.complete_call(ctx_r.call, [], horizon_until=ctx_r.horizon_target, returned_at=4.0)

    w.advance_to(5.0)
    ctx_refill = w.start_call("12_timeline", "refill")
    assert len(ctx_refill.open_commands) == 1
    assert ctx_refill.open_commands[0]["id"] == cmd.id
    assert ctx_refill.open_commands[0]["age_s"] == 2.0
    assert len(ctx_refill.open_commands[0]["events_played"]) == 1
    assert len(ctx_refill.open_commands[0]["events_scheduled"]) == 1
    prompt = build_timeline_prompt(ctx_refill)
    assert "Open Commands" in prompt
    assert "done_commands" in prompt
    assert "Continue any open commands" in prompt

    res = w.complete_call(ctx_refill.call, [], horizon_until=ctx_refill.horizon_target, returned_at=6.0, done_commands=[cmd.id])
    assert res.done_commands_marked == [cmd.id]
    assert cmd.done is True
    assert w.rooms["12_timeline"].open_commands(6.0) == []


def test_queued_reacting_when_reacting_already_in_flight_never_blocks_fast():
    w = _world()
    w.enqueue_command("12_timeline", "PlayerBody", "chase rat", send_time=0.0)
    ctx_f1 = w.start_call("12_timeline", "player_fast", target_actor="PlayerBody")
    ctx_r1 = w.start_call("12_timeline", "reacting")

    # Second player sends a command while reacting is already in flight
    w.advance_to(1.0)
    w.enqueue_command("12_timeline", "PlayerBody_2", "go east", send_time=1.0)
    assert w.pick_next_fast_calls() == [("12_timeline", "PlayerBody_2")]
    ctx_f2 = w.start_call("12_timeline", "player_fast", target_actor="PlayerBody_2")
    assert w.pick_next_call() is None  # one room-wide call per room

    w.complete_call(ctx_f1.call, [], horizon_until=ctx_f1.horizon_target, returned_at=1.2)
    w.complete_call(ctx_f2.call, [], horizon_until=ctx_f2.horizon_target, returned_at=1.3)
    w.complete_call(ctx_r1.call, [], horizon_until=ctx_r1.horizon_target, returned_at=2.0)

    # Queued reacting now runs for PlayerBody_2's command
    assert w.pick_next_call() == ("12_timeline", "reacting")
    ctx_r2 = w.start_call("12_timeline", "reacting")
    assert [c.actor for c in ctx_r2.pending_commands] == ["PlayerBody_2"]
    assert ctx_r2.excluded_actors == ["PlayerBody_2"]


def test_arrival_reacting_uses_longer_arrival_horizon():
    w = _world()
    w.rooms["12_timeline"].schedule = [
        TimelineEvent(
            id="dep",
            at=1.0,
            kind="consequence",
            actor="PlayerBody",
            ending_status={"HasEnded": False, "NewLevel": "timeline_medusa", "PersistencyKeys": ["PlayerBody"]},
        )
    ]
    w.advance_to(1.0)
    assert w.pick_next_call() == ("timeline_medusa", "reacting")
    ctx = w.start_call("timeline_medusa", "reacting")
    assert ctx.cutoff == 5.5
    assert ctx.horizon_target == 33.5  # 5.5 + 28.0 arrival_horizon_s
    assert ctx.excluded_actors == []


def test_live_timeline_levels_have_new_nowaiting_and_reacting_settings():
    names = ["12_timeline", "timeline_medusa", "timeline_east", "timeline_west", "timeline_exit"]
    for name in names:
        d = json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))
        assert "Continuing an open command is not a new action." in d["Behaviors"]["NoWaiting"]
        cfg = TimelineConfig.from_level(d)
        assert cfg.profiles["reacting"].reasoning_effort == "medium"
        assert cfg.profiles["reacting"].cutoff_s == 4.5
        assert cfg.profiles["reacting"].max_completion_tokens == 12000
        assert cfg.profiles["reacting"].horizon_s == 10.0
        assert cfg.profiles["refill"].cutoff_s == 16.0
        assert cfg.arrival_horizon_s == 28.0
        assert cfg.arrival_max_completion_tokens == 16000
