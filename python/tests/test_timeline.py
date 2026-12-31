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
            "command": CallProfile(cutoff_s=4.0, horizon_s=12.0, refill_threshold_s=6.0, reasoning_effort="medium"),
            "arrival": CallProfile(cutoff_s=4.0, horizon_s=12.0, refill_threshold_s=6.0, reasoning_effort="medium"),
            "refill": CallProfile(cutoff_s=2.0, horizon_s=12.0, refill_threshold_s=6.0, reasoning_effort="low"),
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


def test_command_overwrite_cancel_and_batching():
    w = _make_world()
    c1 = w.enqueue_command("tl_cell", "PlayerBody", "look", send_time=0.0)
    c2 = w.overwrite_command("tl_cell", "PlayerBody", "summon crowbar", send_time=0.0)
    assert c1.cancelled and not c2.cancelled

    # Start command call (1 in flight per room)
    assert w.pick_next_call() == ("tl_cell", "command")
    ctx = w.start_call("tl_cell", "command")
    assert [c.text for c in ctx.pending_commands] == ["summon crowbar"]
    assert w.pick_next_call() is None  # one call in flight per room; tl_medusa is empty so no refill

    # Commands arriving during in-flight call are batched into the next call
    w.enqueue_command("tl_cell", "PlayerBody", "open door", send_time=1.0)
    w.enqueue_command("tl_cell", "PlayerBody", "walk north", send_time=1.5)
    w.advance_to(2.0)
    w.complete_call(ctx.call, [], horizon_until=12.0, returned_at=2.0)

    assert w.pick_next_call() == ("tl_cell", "command")
    ctx2 = w.start_call("tl_cell", "command")
    assert [c.text for c in ctx2.pending_commands] == ["open door", "walk north"]


def test_present_lock_and_cutoff_enforcement():
    w = _make_world()
    # Pre-seed an event at 2.0s (before cutoff 4.0s) and one at 6.0s (after cutoff)
    w.rooms["tl_cell"].schedule = [
        TimelineEvent(
            id="locked_ev",
            at=2.0,
            kind="consequence",
            actor="Rat",
            narration="Rat scurries.",
            grid_delta={"0,0": "Floor;Rat"},
        ),
        TimelineEvent(
            id="unlocked_ev",
            at=6.0,
            kind="intent",
            actor="Rat",
            narration="Old future plan.",
        ),
    ]
    w.enqueue_command("tl_cell", "PlayerBody", "wait", send_time=0.0)
    ctx = w.start_call("tl_cell", "command")
    assert ctx.cutoff == 4.0
    # Projected state at cutoff already includes locked_ev!
    assert ctx.projected_grid[0][0] == "Floor;Rat"
    assert [e.id for e in ctx.locked_events] == ["locked_ev"]
    assert [e.id for e in ctx.existing_future_events] == ["unlocked_ev"]

    # Model tries to write an event before cutoff (3.0s) and a valid one at 4.5s
    res = w.complete_call(
        ctx.call,
        [
            TimelineEvent(id="bad", at=3.0, kind="intent", actor="PlayerBody", narration="Too early"),
            TimelineEvent(id="good", at=4.5, kind="intent", actor="PlayerBody", narration="On time"),
        ],
        horizon_until=12.0,
        returned_at=1.5,
    )
    assert res.status == "applied"
    assert res.cutoff_violations == 1
    assert [e.id for e in w.rooms["tl_cell"].schedule] == ["locked_ev", "good"]


def test_late_result_shift_when_nothing_played_and_redo_when_event_played():
    # Case 1: Late result, nothing played in (cutoff, returned_at] -> shift forward to now
    w = _make_world()
    w.enqueue_command("tl_cell", "PlayerBody", "summon knife", send_time=0.0)
    ctx = w.start_call("tl_cell", "command")
    assert ctx.cutoff == 4.0
    w.advance_to(5.0)  # nothing played between 4.0 and 5.0
    res = w.complete_call(
        ctx.call,
        [TimelineEvent(id="e1", at=4.0, kind="intent", actor="PlayerBody", narration="Knife appears")],
        horizon_until=12.0,
        returned_at=5.0,
    )
    assert res.status == "late_shifted"
    assert res.shift_s == 1.0
    assert w.rooms["tl_cell"].schedule[0].at == 5.0

    # Case 2: Late result, something played in (cutoff, returned_at] -> discard & redo
    w2 = _make_world()
    w2.rooms["tl_cell"].schedule = [
        TimelineEvent(id="gap_ev", at=4.5, kind="consequence", actor="Rat", narration="Rat bites!")
    ]
    w2.enqueue_command("tl_cell", "PlayerBody", "dodge", send_time=0.0)
    ctx2 = w2.start_call("tl_cell", "command")
    w2.advance_to(5.0)  # gap_ev plays at 4.5s!
    res2 = w2.complete_call(
        ctx2.call,
        [TimelineEvent(id="stale", at=4.0, kind="intent", actor="PlayerBody", narration="Stale")],
        horizon_until=12.0,
        returned_at=5.0,
    )
    assert res2.status == "late_discarded_redo"
    assert res2.events_played_in_gap == 1
    assert w2.rooms["tl_cell"].needs_redo is True
    assert w2.pick_next_call() == ("tl_cell", "command")


def test_cross_room_arrival_priority_and_empty_room_no_refill():
    w = _make_world()
    # tl_medusa is empty, so only tl_cell gets refill when no commands
    assert w.pick_next_call() == ("tl_cell", "refill")

    # Schedule a transition from tl_cell to tl_medusa at t=1.0
    w.rooms["tl_cell"].schedule = [
        TimelineEvent(
            id="leave",
            at=1.0,
            kind="intent",
            actor="PlayerBody",
            perceivers=["PlayerBody"],
            narration="You step north.",
            ending_status={
                "NewLevel": "tl_medusa",
                "PersistencyKeys": ["PlayerBody"],
                "MessageToNewLevel": "Player arrived from south.",
            },
        )
    ]
    w.rooms["tl_cell"].horizon_until = 12.0
    played = w.advance_to(1.0)
    assert len(played) == 1
    assert "PlayerBody" not in w.rooms["tl_cell"].players
    assert "PlayerBody" in w.rooms["tl_medusa"].players
    # Arrival takes priority over everything else, and tl_cell (now empty) stops refilling
    assert w.pick_next_call() == ("tl_medusa", "arrival")
    ctx = w.start_call("tl_medusa", "arrival")
    assert ctx.elapsed_since_active_s == 1.0
    assert "PlayerBody" in ctx.projected_objects


def test_perceivers_and_prompt_parser_and_levels():
    ev = TimelineEvent(id="x", at=5.0, kind="intent", actor="PlayerBody", perceivers=["PlayerBody"], narration="Secret")
    assert ev.narration_for("PlayerBody") == "Secret"
    assert ev.narration_for("OtherPlayer") is None

    raw = """<response>
    {
      "horizon_until": 15.0,
      "events": [
        {
          "at": 5.0,
          "kind": "consequence",
          "actor": "Medusa",
          "perceivers": ["all"],
          "dangerous": true,
          "narration": "Her gaze sweeps the hall.",
          "grid_delta": {"3,4": "Floor;DangerMark"}
        }
      ]
    }
    </response>"""
    events, horizon, err = parse_timeline_response(raw, source_command_ids=["c1"])
    assert err is None
    assert horizon == 15.0
    assert len(events) == 1
    assert events[0].kind == "consequence"
    assert events[0].dangerous is True

    # Verify all 5 timeline levels exist and share KV-cache prefix
    names = ["tl_cell", "tl_east", "tl_west", "tl_medusa", "tl_exit"]
    loaded = [json.loads((TIMELINE_LEVELS / f"{n}.json").read_text(encoding="utf-8")) for n in names]
    ref = list(loaded[0]["Behaviors"].items())[:25]
    for d in loaded:
        assert d["Timeline"]["enabled"] is True
        assert list(d["Behaviors"].items())[:25] == ref
