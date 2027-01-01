import json

from core.engine.timeline import TimelineConfig, TimelineEvent, TimelineWorld
from core.prompts.timeline_prompt import build_timeline_prompt, parse_timeline_reply


def _world():
    w = TimelineWorld(TimelineConfig())
    g = [["Floor" for _ in range(4)] for _ in range(4)]
    g[1][1] = "Floor;PlayerBody"
    g[2][2] = "Floor;Rat"
    w.add_room(
        "12_timeline",
        objects={
            "PlayerBody": {"z_index": 500, "in_grid": True, "state": "Healthy (15/15)"},
            "Rat": {"z_index": 350, "in_grid": True, "state": "scurrying"},
        },
        grid=g,
        behaviors=json.dumps({"General": "test"}),
        players={"PlayerBody"},
    )
    w.add_room(
        "timeline_medusa",
        objects={"Medusa": {"z_index": 400, "in_grid": True, "state": "alive"}},
        grid=[["Floor" for _ in range(4)] for _ in range(4)],
        behaviors=json.dumps({"General": "test"}),
        players=set(),
    )
    w.rooms["12_timeline"].prefilled = True
    w.rooms["12_timeline"].horizon_until = 38.0
    return w


def test_superseding_older_open_command_and_done_commands_parse():
    w = _world()
    c1 = w.enqueue_command("12_timeline", "PlayerBody", "chase the rat", send_time=1.0)
    assert c1.is_open and c1.superseded_count == 0
    w.advance_to(3.0)
    c2 = w.enqueue_command("12_timeline", "PlayerBody", "summon a hammer", send_time=3.0)
    assert c1.superseded is True and not c1.is_open
    assert c2.is_open and c2.superseded_count == 1

    ctx = w.start_call("12_timeline", "player_fast", target_actor="PlayerBody")
    assert len(ctx.open_commands) == 1
    assert ctx.open_commands[0]["id"] == c2.id
    assert ctx.open_commands[0]["replaced_older_commands"] == 1

    raw = json.dumps({
        "done_commands": [c2.id],
        "events": [{"at": 4.5, "kind": "intent", "actor": "PlayerBody", "command_id": c2.id, "narration": "Done."}],
    })
    evs, _, done_ids, err = parse_timeline_reply(raw)
    assert err is None
    assert done_ids == [c2.id]
    assert evs[0].source_command_ids == [c2.id]


def test_refill_rewrites_from_cutoff_and_protects_fast_and_reacting_events():
    w = _world()
    room = w.rooms["12_timeline"]
    # Existing schedule: a refill rat event at 20.0, a player_fast event at 18.0, a reacting rat event at 19.0
    room.schedule = [
        TimelineEvent(id="p_fast", at=18.0, kind="intent", actor="PlayerBody", source_call_type="player_fast"),
        TimelineEvent(id="r_react", at=19.0, kind="intent", actor="Rat", source_call_type="reacting"),
        TimelineEvent(id="r_old_refill", at=22.0, kind="intent", actor="Rat", source_call_type="refill"),
    ]
    w.advance_to(1.0)
    ctx = w.start_call("12_timeline", "refill")
    # Refill cutoff is now + 16.0 = 17.0 (not horizon_until=38.0!)
    assert ctx.cutoff == 17.0
    assert ctx.reference_time == 17.0
    assert ctx.horizon_target == 39.0

    res = w.complete_call(
        ctx.call,
        [
            TimelineEvent(id="p_overwrite", at=17.5, kind="intent", actor="PlayerBody"),
            TimelineEvent(id="p_after", at=20.0, kind="intent", actor="PlayerBody"),
            TimelineEvent(id="r_overwrite", at=18.5, kind="intent", actor="Rat"),
            TimelineEvent(id="r_new", at=21.0, kind="intent", actor="Rat"),
        ],
        horizon_until=ctx.horizon_target,
        returned_at=6.0,
    )
    assert res.dropped_refill_overwrites == 2
    ids = [e.id for e in room.schedule]
    assert "p_fast" in ids and "r_react" in ids
    assert "p_overwrite" not in ids and "r_overwrite" not in ids
    assert "r_old_refill" not in ids  # old refill event was replaced
    assert "p_after" in ids and "r_new" in ids


def test_arrival_reacting_has_16000_cap_and_medium_effort():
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
    ctx = w.start_call("timeline_medusa", "reacting")
    assert ctx.profile.reasoning_effort == "medium"
    assert ctx.profile.max_completion_tokens == 16000
    assert ctx.horizon_target == 33.5
