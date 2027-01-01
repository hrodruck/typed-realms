import json

from core.engine.timeline import TimelineEvent
from core.prompts.timeline_prompt import build_timeline_prompt, parse_timeline_response
from tests.test_timeline import _make_world, _prefill


def setup_reaction():
    w = _make_world()
    _prefill(w)
    room = w.rooms["12_timeline"]
    room.horizon_until = 30.0
    room.schedule = [
        TimelineEvent(id="p_before", at=5.0, kind="intent", actor="PlayerBody"),
        TimelineEvent(id="p_after", at=7.0, kind="intent", actor="PlayerBody"),
        TimelineEvent(id="r1", at=6.5, kind="consequence", actor="Rat"),
        TimelineEvent(id="r2", at=9.0, kind="consequence", actor="Rat"),
        TimelineEvent(id="r3", at=25.0, kind="consequence", actor="Rat"),
    ]
    w.advance_to(1.0)
    w.enqueue_command("12_timeline", "PlayerBody", "look around", send_time=1.0)
    return w, room, w.start_call("12_timeline", "reacting")


def test_reaction_replaces_only_included_actors_and_cancel_removes_plan():
    w, room, ctx = setup_reaction()
    events, _, err = parse_timeline_response(json.dumps({"events": [
        {"at": 6.0, "actor": "PlayerBody", "kind": "intent"},
    ]}))
    assert err is None
    prompt = build_timeline_prompt(ctx)
    w.complete_call(ctx.call, events, horizon_until=ctx.horizon_target, returned_at=1.0)
    assert [e.id if e.actor == "Rat" else (e.actor, e.at) for e in room.schedule] == [
        ("PlayerBody", 5.0), ("PlayerBody", 6.0), "r1", "r2", "r3"
    ]
    assert room.horizon_until == 30.0
    assert '"kind": "cancel"' in prompt
    assert "Refills plan every active actor through the whole window up to horizon_target." in prompt

    w.enqueue_command("12_timeline", "PlayerBody", "stop", send_time=1.0)
    ctx = w.start_call("12_timeline", "reacting")
    events, _, err = parse_timeline_response(json.dumps({"events": [
        {"at": ctx.cutoff, "actor": "Rat", "kind": "cancel"},
    ]}))
    assert err is None
    w.complete_call(ctx.call, events, horizon_until=ctx.horizon_target, returned_at=1.0)
    assert [(e.actor, e.at) for e in room.schedule] == [("PlayerBody", 5.0), ("PlayerBody", 6.0)]


def test_late_reaction_preserves_other_actors():
    w, room, ctx = setup_reaction()
    w.advance_to(6.5)
    events, _, err = parse_timeline_response(json.dumps({"events": [
        {"at": ctx.cutoff, "actor": "PlayerBody", "kind": "intent"},
    ]}))
    assert err is None
    result = w.complete_call(ctx.call, events, horizon_until=ctx.horizon_target, returned_at=6.5)
    assert result.status == "late_shifted"
    assert [e.id for e in room.schedule if e.actor == "Rat"] == ["r2", "r3"]
    assert "r1" in [e.id for _, e in room.played_history]
