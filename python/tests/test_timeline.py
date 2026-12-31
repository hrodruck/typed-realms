import json
from pathlib import Path

from core.engine.timeline import (
    CallProfile,
    TimelineConfig,
    TimelineEvent,
    TimelineWorld,
)
from core.prompts.timeline_prompt import build_timeline_prompt, parse_timeline_response

TIMELINE_LEVELS = Path(__file__).resolve().parents[1] / "levels" / "timeline"


def _simple_grid():
    return [["Floor" for _ in range(4)] for _ in range(4)]


def _make_world():
    cfg = TimelineConfig(
        tick_step_s=0.5,
        danger_lead_s=4.5,
        profiles={
            "reacting": CallProfile(cutoff_override_s=4.0, horizon_s=16.0, refill_threshold_s=8.5),
            "refill": CallProfile(cutoff_override_s=2.0, horizon_s=16.0, refill_threshold_s=8.5, reasoning_effort="low"),
        },
    )
    w = TimelineWorld(cfg)
    g = _simple_grid()
    g[1][1] = "Floor;PlayerBody"
    w.add_room(
        "tl_cell",
        objects={"PlayerBody": {"z_index": 500, "in_grid": True, "state": "Healthy (15/15)"}},
        grid=g,
        behaviors='{"OneAction": "test"}',
        players={"PlayerBody"},
    )
    w.add_room(
        "tl_medusa",
        objects={"Medusa": {"z_index": 400, "in_grid": True, "state": "alive"}},
        grid=_simple_grid(),
        behaviors='{"OneAction": "test"}',
        players=set(),
    )
    return w


def _prefill(w, room="tl_cell"):
    w.rooms[room].prefilled = False
    assert w.pick_next_call() == (room, "refill")
    ctx = w.start_call(room, "refill")
    assert ctx.call.prefill
    w.complete_call(ctx.call, [], horizon_until=16.0, returned_at=w.now)
    return ctx


def test_cutoff_is_derived_from_cap_and_throughput():
    p = CallProfile(max_completion_tokens=7000, ttft_s=0.3, tokens_per_s=950.0)
    assert abs(p.cutoff_s - (0.3 + 7000 / 950.0)) < 1e-9
    assert 7.5 < p.cutoff_s < 8.0


def test_prefill_then_overwrite_cancel_and_batching():
    w = _make_world()
    _prefill(w)
    c1 = w.enqueue_command("tl_cell", "PlayerBody", "look", send_time=0.0)
    c2 = w.overwrite_command("tl_cell", "PlayerBody", "summon crowbar", send_time=0.0)
    assert c1.cancelled and not c2.cancelled

    assert w.pick_next_call() == ("tl_cell", "reacting")
    ctx = w.start_call("tl_cell", "reacting")
    assert [c.text for c in ctx.pending_commands] == ["summon crowbar"]
    assert w.pick_next_call() is None

    w.enqueue_command("tl_cell", "PlayerBody", "open door", send_time=1.0)
    w.enqueue_command("tl_cell", "PlayerBody", "walk north", send_time=1.5)
    w.advance_to(2.0)
    w.complete_call(ctx.call, [], horizon_until=16.0, returned_at=2.0)

    assert w.pick_next_call() == ("tl_cell", "reacting")
    ctx2 = w.start_call("tl_cell", "reacting")
    assert [c.text for c in ctx2.pending_commands] == ["open door", "walk north"]


def test_present_lock_and_cutoff_enforcement():
    w = _make_world()
    _prefill(w)
    w.rooms["tl_cell"].schedule = [
        TimelineEvent(id="locked_ev", at=2.0, kind="consequence", actor="Rat", narration="Rat scurries.", grid_delta={"0,0": "Floor;Rat"}),
        TimelineEvent(id="unlocked_ev", at=6.0, kind="intent", actor="Rat", narration="Old future plan."),
    ]
    w.enqueue_command("tl_cell", "PlayerBody", "wait", send_time=0.0)
    ctx = w.start_call("tl_cell", "reacting")
    assert ctx.cutoff == 4.0
    assert ctx.projected_grid[0][0] == "Floor;Rat"
    assert [e.id for e in ctx.locked_events] == ["locked_ev"]
    assert [e.id for e in ctx.existing_future_events] == ["unlocked_ev"]

    res = w.complete_call(
        ctx.call,
        [
            TimelineEvent(id="bad", at=3.0, kind="intent", actor="PlayerBody", narration="Too early"),
            TimelineEvent(id="good", at=4.5, kind="intent", actor="PlayerBody", narration="On time"),
        ],
        horizon_until=16.0,
        returned_at=1.5,
    )
    assert res.status == "applied"
    assert res.cutoff_violations == 1
    assert [e.id for e in w.rooms["tl_cell"].schedule] == ["locked_ev", "good"]


def test_late_result_always_shifts_even_when_something_played():
    w = _make_world()
    _prefill(w)
    w.enqueue_command("tl_cell", "PlayerBody", "summon knife", send_time=0.0)
    ctx = w.start_call("tl_cell", "reacting")
    assert ctx.cutoff == 4.0
    w.advance_to(5.0)
    res = w.complete_call(
        ctx.call,
        [TimelineEvent(id="e1", at=4.0, kind="intent", actor="PlayerBody", narration="Knife appears")],
        horizon_until=16.0,
        returned_at=5.0,
    )
    assert res.status == "late_shifted" and res.shift_s == 1.0
    assert w.rooms["tl_cell"].schedule[0].at == 5.0

    w2 = _make_world()
    _prefill(w2)
    w2.rooms["tl_cell"].schedule = [
        TimelineEvent(id="gap_ev", at=4.5, kind="consequence", actor="Rat", narration="Rat bites!")
    ]
    w2.enqueue_command("tl_cell", "PlayerBody", "dodge", send_time=0.0)
    ctx2 = w2.start_call("tl_cell", "reacting")
    w2.advance_to(5.0)
    res2 = w2.complete_call(
        ctx2.call,
        [TimelineEvent(id="late", at=4.0, kind="intent", actor="PlayerBody", narration="Dodges")],
        horizon_until=16.0,
        returned_at=5.0,
    )
    assert res2.status == "late_shifted"
    assert res2.events_played_in_gap == 1
    assert [e.id for e in w2.rooms["tl_cell"].schedule] == ["late"]
    assert w2.rooms["tl_cell"].schedule[0].at == 5.0
    # No redo: nothing is queued unless something new arrives.
    assert w2.pick_next_call() is None or w2.pick_next_call()[1] == "refill"


def test_queued_arrival_is_reacting_and_dormant_catch_up_and_no_refill_past_departure():
    w = _make_world()
    _prefill(w)
    w.rooms["tl_cell"].schedule = [
        TimelineEvent(
            id="leave",
            at=1.0,
            kind="intent",
            actor="PlayerBody",
            narration="You step north.",
            ending_status={"NewLevel": "tl_medusa", "PersistencyKeys": ["PlayerBody"], "MessageToNewLevel": "Player arrived."},
        )
    ]
    # A scheduled departure stops refills for this room.
    w.rooms["tl_cell"].horizon_until = 1.0
    assert w.pick_next_call() is None
    w.advance_to(1.0)
    assert "PlayerBody" not in w.rooms["tl_cell"].players
    assert "PlayerBody" in w.rooms["tl_medusa"].players
    # The queued arrival is handled by the same reacting call type as commands.
    assert w.pick_next_call() == ("tl_medusa", "reacting")
    ctx = w.start_call("tl_medusa", "reacting")
    assert ctx.elapsed_dormant_s == 1.0
    assert "PlayerBody" in ctx.projected_objects
    prompt = build_timeline_prompt(ctx)
    assert "CALL MODE: REACTING" in prompt
    assert "ARRIVAL" not in prompt
    assert "dormant for 1.0s" in prompt


def test_perceivers_and_prompt_parser_and_levels():
    ev = TimelineEvent(id="x", at=5.0, kind="intent", actor="PlayerBody", perceivers=["PlayerBody"], narration="Secret")
    assert ev.narration_for("PlayerBody") == "Secret"
    assert ev.narration_for("OtherPlayer") is None

    raw = """<response>
    {"horizon_until": 15.0, "events": [{"at": 5.0, "kind": "consequence", "actor": "Medusa", "dangerous": true, "narration": "Her gaze sweeps the hall."}]}
    </response>"""
    events, horizon, err = parse_timeline_response(raw, source_command_ids=["c1"])
    assert err is None and horizon == 15.0 and len(events) == 1
    assert events[0].kind == "consequence" and events[0].dangerous is True

    names = ["tl_cell", "tl_east", "tl_west", "tl_medusa", "tl_exit"]
    loaded = [json.loads((TIMELINE_LEVELS / f"{n}.json").read_text(encoding="utf-8")) for n in names]
    ref = list(loaded[0]["Behaviors"].items())[:25]
    for d in loaded:
        assert d["Timeline"]["enabled"] is True
        assert list(d["Behaviors"].items())[:25] == ref
