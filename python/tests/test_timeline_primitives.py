"""Unit tests for Timeline primitives mode (engine, streaming parser, runner, salience)."""

from __future__ import annotations

import asyncio
import copy
import json

import pytest

from core.engine.timeline import TimelineConfig, TimelineWorld
from core.engine.timeline_primitives import (
    InboxNotice,
    PrimitiveEvent,
    RoomPrimitivesState,
    compute_mark_tiles,
    compute_wander_area,
    find_object,
)
from core.prompts.timeline_primitives_prompt import (
    IncrementalEventsParser,
    build_primitives_prompt,
    parse_primitives_reply,
)


def _sample_world() -> tuple[TimelineWorld, str]:
    cfg = TimelineConfig.from_level({"Timeline": {"enabled": True, "Mode": "primitives"}})
    w = TimelineWorld(cfg)
    objs = {
        "Floor": {"in_grid": True, "RigidBody": False},
        "Wall": {"in_grid": True, "RigidBody": True},
        "PlayerBody": {"in_grid": True, "RigidBody": True, "Speed": 1.0, "state": "warrior"},
        "Rat": {"in_grid": True, "RigidBody": True, "Speed": 1.0, "state": "rat"},
        "IronDoor": {"in_grid": True, "RigidBody": True, "state": "locked door"},
        "DangerMark": {"in_grid": True, "RigidBody": False},
    }
    grid = [
        ["Wall", "Wall", "IronDoor", "Wall", "Wall"],
        ["Wall", "Floor", "Floor", "Floor", "Wall"],
        ["Wall", "Floor", "Floor;Rat", "Floor", "Wall"],
        ["Wall", "Floor", "Floor", "Floor;PlayerBody", "Wall"],
        ["Wall", "Wall", "Wall", "Wall", "Wall"],
    ]
    w.add_room("cell", objs, grid, behaviors='{"General": "test"}', players={"PlayerBody"})
    return w, "cell"


def test_primitives_config_and_single_lane():
    cfg = TimelineConfig.from_level({"Timeline": {"enabled": True, "Mode": "primitives"}})
    assert cfg.is_primitives is True
    assert cfg.profile_for("primitives").reasoning_effort == "low"
    assert cfg.profile_for("primitives").max_completion_tokens == 3000

    legacy = TimelineConfig.from_level({"Timeline": {"enabled": True}})
    assert legacy.is_primitives is False

    w, rid = _sample_world()
    w.enqueue_command(rid, "PlayerBody", "open the door")
    assert w.pick_next_fast_calls() == []
    assert w.pick_next_call() == (rid, "primitives")


def test_move_to_adjacent_and_arrived_outcome():
    w, rid = _sample_world()
    room = w.rooms[rid]
    prim: RoomPrimitivesState = room.primitives
    ev = PrimitiveEvent(
        id="e1", at=0.1, actor="PlayerBody", command_id="cmd_1",
        primitive_kind="move_to", primitive_spec={"target": "IronDoor", "stop": "adjacent"},
    )
    prim.add_events([ev], cutoff=0.0)
    w.advance_to(6.0)
    pos = find_object(room.grid, "PlayerBody")
    assert len(pos) == 1
    assert max(abs(pos[0][0] - 0), abs(pos[0][1] - 2)) == 1
    assert any(o.actor == "PlayerBody" and o.outcome == "arrived" for o in prim.outcomes)


def test_move_away_unreachable_vs_cornered():
    w, rid = _sample_world()
    room = w.rooms[rid]
    prim: RoomPrimitivesState = room.primitives
    # Rat at (2,2), PlayerBody at (3,3) -> dist 1. Asking distance 10 should move to (1,1) and emit safe_as_far_as_possible.
    ev = PrimitiveEvent(
        id="e2", at=0.1, actor="Rat",
        primitive_kind="move_away", primitive_spec={"from": "PlayerBody", "distance": 10},
    )
    prim.add_events([ev], cutoff=0.0)
    w.advance_to(5.0)
    rat_pos = find_object(room.grid, "Rat")[0]
    assert max(abs(rat_pos[0] - 3), abs(rat_pos[1] - 3)) == 2
    assert any(o.actor == "Rat" and o.outcome == "safe_as_far_as_possible" for o in prim.outcomes)

    # Now Rat is already at (1,1), farthest tile; asking distance 10 again cannot gain any distance -> cornered.
    prim.outcomes.clear()
    ev2 = PrimitiveEvent(
        id="e3", at=5.1, actor="Rat",
        primitive_kind="move_away", primitive_spec={"from": "PlayerBody", "distance": 10},
    )
    prim.add_events([ev2], cutoff=5.0)
    w.advance_to(6.0)
    assert any(o.actor == "Rat" and o.outcome == "cornered" for o in prim.outcomes)


def test_wander_formats_and_carry():
    area1 = compute_wander_area({"center": [2, 2], "radius": 1}, (2, 2))
    assert (1, 1) in area1 and (3, 3) in area1 and len(area1) == 9
    area2 = compute_wander_area({"tiles": [[1, 1], [1, 2]]}, (1, 1))
    assert area2 == {(1, 1), (1, 2)}

    w, rid = _sample_world()
    room = w.rooms[rid]
    prim: RoomPrimitivesState = room.primitives
    prim.add_events([
        PrimitiveEvent(id="c1", at=0.1, actor="PlayerBody", primitive_kind="carry", primitive_spec={"object": "Rat", "by": "PlayerBody"}),
        PrimitiveEvent(id="m1", at=0.2, actor="PlayerBody", primitive_kind="move_to", primitive_spec={"target": [3, 1], "stop": "on"}),
    ], cutoff=0.0)
    w.advance_to(4.0)
    assert room.objects["Rat"].get("carried_by") == "PlayerBody"
    assert find_object(room.grid, "PlayerBody") == [(3, 1)]
    assert find_object(room.grid, "Rat") == [(3, 1)]


def test_mark_cone_and_clear_and_entered_mark_notice():
    w, rid = _sample_world()
    room = w.rooms[rid]
    prim: RoomPrimitivesState = room.primitives
    tiles = compute_mark_tiles(room.grid, room.objects, "Rat", {"shape": "cone", "origin": [1, 2], "direction": "south", "length": 2})
    assert (2, 2) in tiles and (3, 1) in tiles and (3, 2) in tiles and (3, 3) in tiles

    prim.add_events([
        PrimitiveEvent(id="mk", at=0.1, actor="Rat", primitive_kind="mark",
                       primitive_spec={"shape": "cone", "origin": [1, 2], "direction": "south", "length": 2, "marker": "DangerMark", "duration": 2.0}),
    ], cutoff=0.0)
    w.advance_to(0.5)
    assert "DangerMark" in room.grid[3][3]
    assert any(n.kind == "entered_mark" and n.actor == "PlayerBody" for n in prim.notices)
    w.advance_to(2.5)
    assert "DangerMark" not in room.grid[3][3]


def test_streaming_incremental_parser_and_salience():
    parser = IncrementalEventsParser(default_at=5.0)
    full = '<response>\n{"done_commands": ["cmd_1"], "events": [{"at": 5.0, "actor": "PlayerBody", "move_to": {"target": "IronDoor", "stop": "adjacent"}, "narrate": "You head for the door.", "salience": "high"}, {"at": 5.0, "actor": "Rat", "continue": true, "narrate": "The rat twitches.", "salience": "ambient"}]}\n</response>'
    got = []
    for i in range(1, len(full) + 1, 7):
        got.extend(parser.feed(full[:i]))
    got.extend(parser.feed(full))
    assert len(got) == 2
    assert got[0].actor == "PlayerBody" and got[0].salience == "high"
    assert got[1].actor == "Rat" and got[1].primitive_kind == "continue" and got[1].salience == "ambient"

    events, done, err = parse_primitives_reply(full, default_at=5.0)
    assert err is None
    assert done == ["cmd_1"]
    assert len(events) == 2


def test_adaptive_cutoff():
    cfg = TimelineConfig.from_level({"Timeline": {"enabled": True, "Mode": "primitives"}})
    prim = RoomPrimitivesState()
    assert prim.adaptive_cutoff_s(cfg) == 2.5
    for lat in [0.8, 1.0, 1.2, 1.5, 2.0]:
        prim.record_latency(lat)
    c = prim.adaptive_cutoff_s(cfg)
    assert cfg.primitives_cutoff_min_s <= c <= cfg.primitives_cutoff_max_s


def test_prompt_builder_order():
    w, rid = _sample_world()
    w.enqueue_command(rid, "PlayerBody", "chase the rat")
    ctx = w.start_call(rid, "primitives")
    prompt = build_primitives_prompt(ctx)
    assert prompt.index("## Rules (Behaviors)") < prompt.index("## Projected World")
    assert prompt.index("## Projected World") < prompt.index("## Outbox from the cutoff onward")
    assert prompt.index("## Outbox from the cutoff onward") < prompt.index("## Recent Played Events")
    assert prompt.index("## Recent Played Events") < prompt.index("## Inbox")
    assert "Required Actors" in prompt


def test_departure_closes_actor_plan_and_empty_room_makes_no_calls():
    w, rid = _sample_world()
    room = w.rooms[rid]
    dest = w.add_room("next", {}, copy.deepcopy(room.grid), behaviors="{}")
    prim: RoomPrimitivesState = room.primitives
    cmd = w.enqueue_command(rid, "PlayerBody", "go to the next room")
    rat_cmd = w.enqueue_command(rid, "Rat", "wait", kind="message")
    w.advance_to(0.0)
    prim.add_events([
        PrimitiveEvent(id="leave", at=0.1, actor="PlayerBody", command_id=cmd.id,
                       primitive_kind="change_room", primitive_spec={"NewLevel": "next"}),
        PrimitiveEvent(id="after", at=0.1, actor="PlayerBody", primitive_kind="hold",
                       primitive_spec={"duration": 2}),
        PrimitiveEvent(id="later", at=3.0, actor="PlayerBody", primitive_kind="move_to",
                       primitive_spec={"target": [3, 1], "stop": "on"}),
        PrimitiveEvent(id="rat", at=2.0, actor="Rat", primitive_kind="hold",
                       primitive_spec={"duration": 1}),
    ], cutoff=0.0)
    prim._emit_outcome(0.0, "PlayerBody", "move_to", "arrived")
    w.advance_to(0.1)

    assert cmd.done and not cmd.is_open
    assert rat_cmd.is_open
    assert "PlayerBody" not in prim.active
    assert [e.id for e in prim.pending_events] == ["rat"]
    assert not any(o.actor == "PlayerBody" and not o.delivered for o in prim.outcomes)
    assert not room.players
    prim.notices.append(InboxNotice(at=0.1, kind="adjacent", actor="Alice", wake=True))
    w.enqueue_command(rid, "Rat", "wake", kind="message")

    assert w.pick_next_call() == ("next", "primitives")
    dest_cmd = dest.command_queue[-1]
    assert dest_cmd.kind == "arrival" and dest_cmd.is_open
    w.start_call("next", "primitives")
    w.advance_to(4.0)
    assert w.pick_next_call() is None
