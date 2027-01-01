"""Feature-parity tests between the old Turn/Timeline state appliers and Lockstep.

Ensures lockstep reuses the shared state-change logic and supports the full object/world
feature surface without engine-side game meaning or silent field drops.
"""

from __future__ import annotations

import json
from pathlib import Path

from core.engine.lockstep.model_call import parse_room_plan
from core.engine.lockstep.runner import LockstepSessionRunner
from core.engine.lockstep.sim import LockstepWorld, RoomPlan, RoomSim, ScheduledEvent, ScheduledMovement
from core.engine.state_apply import apply_ending_status, apply_object_updates
from core.levels.repository import LevelRepository
from core.parser.response_parser import ResponseParser
from core.prompts.lockstep_prompt import build_lockstep_prompt

LEVELS_DIR = Path(__file__).resolve().parent.parent / "levels"


def _load_level(name: str) -> dict:
    return json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def test_parity_field_merge_sprite_description_fill_cell_and_custom_fields():
    old_objects = {"Cheese": {"state": "fresh", "z_index": 2}}
    old_grid = [["Floor;Cheese"]]
    apply_object_updates(
        old_objects,
        old_grid,
        {
            "Cheese": {
                "state": "melted",
                "sprite_description": "a warm yellow wedge of melted cheese",
                "fill_cell": False,
                "aroma": "sharp",
            },
            "Floor_cracked_1_1": {
                "state": "cracked stone",
                "sprite_description": "cracked gray stone tile",
                "fill_cell": True,
                "z_index": 1,
            },
        },
    )

    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.apply_takeover(RoomPlan(
        takeover_at=0.0,
        events=[
            ScheduledEvent(
                at=0.1,
                kind="place",
                payload={
                    "object": "Cheese",
                    "tile": [7, 7],
                    "state": "fresh",
                    "z_index": 2,
                    "sprite_description": "a wedge of yellow cheese",
                },
            ),
            ScheduledEvent(
                at=0.2,
                kind="set_state",
                payload={
                    "object": "Cheese",
                    "state": "melted",
                    "sprite_description": "a warm yellow wedge of melted cheese",
                    "fill_cell": False,
                    "aroma": "sharp",
                },
            ),
            ScheduledEvent(
                at=0.2,
                kind="place",
                payload={
                    "object": "Floor_cracked_1_1",
                    "tile": [2, 2],
                    "state": "cracked stone",
                    "sprite_description": "cracked gray stone tile",
                    "fill_cell": True,
                    "z_index": 1,
                },
            ),
            ScheduledEvent(
                at=0.2,
                kind="place",
                payload={"object": "Floor_no_fallback", "tile": [2, 3], "state": "plain"},
            ),
        ],
    ))
    sim.advance_to(0.5)

    assert sim.board.objects["Cheese"] == old_objects["Cheese"]
    assert sim.board.objects["Floor_cracked_1_1"] == old_objects["Floor_cracked_1_1"]
    assert "fill_cell" not in sim.board.objects["Floor_no_fallback"]
    assert "sprite_description" not in sim.board.objects["Floor_no_fallback"]


def test_parity_null_delete_and_remove_without_tile():
    parser = ResponseParser()
    level_data = {
        "objects": {"Floor": {"state": "stone"}, "Crate": {"state": "wood"}},
        "grid": [["Floor;Crate", "Floor"]],
    }
    parsed = parser.process_response_data(level_data, {"object_updates": {"Crate": None}})
    assert "Crate" not in parsed["current_objects"]
    assert "Crate" not in parsed["current_grid"][0][0]

    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.apply_takeover(RoomPlan(
        takeover_at=0.0,
        events=[
            ScheduledEvent(at=0.1, kind="place", payload={"object": "CrateA", "tile": [3, 3], "state": "wood"}),
            ScheduledEvent(at=0.1, kind="place", payload={"object": "CrateB", "tile": [3, 4], "state": "wood"}),
            ScheduledEvent(at=0.2, kind="set_state", payload={"object": "CrateA", "state": None}),
            ScheduledEvent(at=0.2, kind="remove", payload={"object": "CrateB"}),
        ],
    ))
    sim.advance_to(0.5)
    assert "CrateA" not in sim.board.objects and not sim.board.find_positions("CrateA")
    assert "CrateB" not in sim.board.objects and not sim.board.find_positions("CrateB")


def test_parity_ending_status_win_and_lose():
    assert apply_ending_status({"HasEnded": True, "HasWon": True, "HasLost": False}) == (True, True, False)
    assert apply_ending_status({"HasLost": True}) == (True, False, True)

    sim_win = RoomSim("lockstep_exit", _load_level("lockstep_exit"))
    plan_win = parse_room_plan(
        json.dumps({"events": [{"at": 0.1, "kind": "end", "HasEnded": True, "HasWon": True, "HasLost": False}]}),
        takeover_at=0.0,
    )
    sim_win.apply_takeover(plan_win)
    sim_win.advance_to(0.5)
    assert (sim_win.has_ended, sim_win.has_won, sim_win.has_lost) == (True, True, False)

    sim_lose = RoomSim("13_lockstep", _load_level("13_lockstep"))
    plan_lose = parse_room_plan(
        json.dumps({"ending_status": {"HasEnded": True, "HasWon": False, "HasLost": True}}),
        takeover_at=0.0,
    )
    sim_lose.apply_takeover(plan_lose)
    sim_lose.advance_to(0.5)
    assert (sim_lose.has_ended, sim_lose.has_won, sim_lose.has_lost) == (True, False, True)


def test_parity_place_non_unique_default_preserves_shared_tiles():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    floor_before = set(sim.board.find_positions("Floor"))
    assert len(floor_before) > 1
    sim.apply_takeover(RoomPlan(
        takeover_at=0.0,
        events=[ScheduledEvent(at=0.1, kind="place", payload={"object": "Floor", "tile": [0, 0]})],
    ))
    sim.advance_to(0.3)
    floor_after = set(sim.board.find_positions("Floor"))
    assert floor_before.issubset(floor_after)
    assert (0, 0) in floor_after


def test_parity_attach_and_detach_via_library_and_place():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    p_pos = sim.board.find_actor("PlayerBody")
    assert p_pos is not None
    adj = (p_pos[0], p_pos[1] - 1)
    sim.apply_takeover(RoomPlan(
        takeover_at=0.0,
        events=[ScheduledEvent(at=0.0, kind="place", payload={"object": "Crate", "tile": [adj[0], adj[1]], "state": "wood"})],
        movements=[ScheduledMovement(at=0.1, actor="PlayerBody", entry="carry", target="Crate")],
    ))
    sim.advance_to(0.5)
    assert "Crate" in sim.attachments.get("PlayerBody", set())

    sim.apply_takeover(RoomPlan(
        takeover_at=0.5,
        movements=[ScheduledMovement(at=0.5, actor="PlayerBody", entry="release", target="Crate")],
    ))
    sim.advance_to(1.0)
    assert "Crate" not in sim.attachments.get("PlayerBody", set())

    sim.apply_takeover(RoomPlan(
        takeover_at=1.0,
        movements=[ScheduledMovement(at=1.0, actor="PlayerBody", entry="carry", target="Crate")],
    ))
    sim.advance_to(1.5)
    assert "Crate" in sim.attachments.get("PlayerBody", set())

    sim.apply_takeover(RoomPlan(
        takeover_at=1.5,
        events=[ScheduledEvent(at=1.5, kind="place", payload={"object": "Crate", "tile": [adj[0], adj[1]]})],
    ))
    sim.advance_to(2.0)
    assert "Crate" not in sim.attachments.get("PlayerBody", set())


def test_parity_change_room_carry_keys_off_grid_arrival_and_full_grid_never_drops():
    world = LockstepWorld("13_lockstep", _load_level)
    entry = world.rooms["13_lockstep"]
    entry.board.objects["Lantern"] = {"state": "lit brass lantern", "sprite_description": "lit lantern", "z_index": 2}
    entry.board.place("Lantern", 4, 4)

    medusa = world._load_room("lockstep_medusa")
    for r in range(medusa.board.rows):
        for c in range(medusa.board.cols):
            medusa.board.grid[r][c] = "Wall"

    ok = world.change_room("PlayerBody", "lockstep_medusa", carry=["Lantern"], note="brought lantern")
    assert ok is True
    assert "PlayerBody" not in entry.board.objects and "Lantern" not in entry.board.objects
    assert "PlayerBody" in medusa.board.objects and "Lantern" in medusa.board.objects
    assert medusa.board.find_actor("PlayerBody") is None
    assert medusa.board.find_actor("Lantern") is None
    arrivals = [m for m in medusa.inbox if m.get("name") == "actor_arrived"]
    assert len(arrivals) == 1
    assert arrivals[0]["note"] == "brought lantern"
    assert arrivals[0]["carried"] == ["Lantern"]


def test_parity_joining_player_handled_by_model_not_engine():
    repo = LevelRepository(LEVELS_DIR)
    entry = {"members": [{"member_id": "m1", "name": "Player 1", "body": "PlayerBody", "inventory": "Inventory"}]}
    runner = LockstepSessionRunner(session_id="s-join", entry=entry, start_level="13_lockstep", repo=repo, use_mock=True)
    room = runner.world.rooms["13_lockstep"]
    before_objs = set(room.board.objects.keys())

    runner.add_joined_player(
        {"member_id": "m2", "name": "Alex", "body": "Alex", "inventory": "Inventory_Alex"},
        "Alex joins. Create their body Alex with starting state.",
    )
    assert set(room.board.objects.keys()) == before_objs
    assert room.board.find_actor("Alex") is None
    assert runner.world.room_of("Alex") is room
    joins = [m for m in room.inbox if m.get("name") == "player_joined"]
    assert len(joins) == 1
    assert joins[0]["actor"] == "Alex"
    assert joins[0]["inventory"] == "Inventory_Alex"
    assert "Alex joins." in joins[0]["note"]


def test_parity_prompt_has_random_data_last_and_previous_plan_after_takeover():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.apply_takeover(RoomPlan(
        takeover_at=0.0,
        events=[ScheduledEvent(at=5.0, kind="narrate", payload={"salience": "high", "text": "Medusa gazes!"})],
        movements=[ScheduledMovement(at=5.5, actor="Rat", entry="wander")],
    ))
    prev = sim.future_plan_after(3.0)
    assert len(prev["events"]) == 1 and prev["events"][0]["at"] == 5.0
    assert len(prev["movements"]) == 1 and prev["movements"][0]["actor"] == "Rat"

    prompt = build_lockstep_prompt(
        room_id="13_lockstep",
        level_data=sim.level_data,
        library=sim.library,
        mark_specs=sim.mark_specs,
        send_time=0.5,
        takeover_at=3.0,
        horizon_end=15.0,
        cutoff_min=1.5,
        cutoff_max=2.8,
        projected_board=sim.board,
        projected_movements={},
        committed_in_window=[],
        recent_events=[],
        open_commands=[],
        inbox=[],
        previous_plan_after_takeover=prev,
    )
    payload_str = prompt.split("## Current Call\n", 1)[1]
    payload = json.loads(payload_str)
    keys = list(payload.keys())
    assert keys[-1] == "RandomData"
    assert isinstance(payload["RandomData"], list) and len(payload["RandomData"]) == 30
    assert payload["previous_plan_after_takeover"] == prev


def test_parity_mark_duration_message_room_and_per_call_movement_args():
    world = LockstepWorld("13_lockstep", _load_level)
    entry = world.rooms["13_lockstep"]
    plan = parse_room_plan(
        json.dumps({
            "movements": [{"at": 0.1, "actor": "Rat", "entry": "wander", "speed": 2.0, "duration": 1.0}],
            "events": [
                {"at": 0.1, "kind": "mark", "id": "m1", "mark": "danger", "shape": "tiles", "params": {"tiles": [[4, 4]]}, "duration": 1.5},
                {"at": 0.2, "kind": "message_room", "to_room": "lockstep_medusa", "note": "footsteps echo from the cell"},
            ],
        }),
        takeover_at=0.0,
    )
    entry.apply_takeover(plan)
    entry.advance_to(0.5)
    assert "m1" in entry.active_marks
    assert "DangerMark" in entry.board.cell_tokens(4, 4)

    world.process_pending_transfers()
    medusa = world.rooms["lockstep_medusa"]
    msgs = [m for m in medusa.inbox if m.get("name") == "room_message"]
    assert len(msgs) == 1 and msgs[0]["note"] == "footsteps echo from the cell"

    entry.advance_to(2.0)
    assert "m1" not in entry.active_marks
    assert "DangerMark" not in entry.board.cell_tokens(4, 4)
