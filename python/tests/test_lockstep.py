"""Focused unit and API tests for the clean lockstep engine."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from core.engine.lockstep import is_lockstep_level
from core.engine.lockstep.clock import LockstepConfig, WorldClock
from core.engine.lockstep.sim import (
    LockstepWorld,
    RoomPlan,
    RoomSim,
    ScheduledEvent,
    ScheduledMovement,
)

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"


def _load_level(name: str) -> dict:
    return json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def test_takeover_early_wait_and_late_freeze():
    cfg = LockstepConfig(period_s=3.0, cutoff_default_s=2.0, cutoff_min_s=1.5, cutoff_max_s=2.8)
    clock = WorldClock(cfg)

    # Scheduled send at k=0 => s=0.0, takeover at 2.0
    assert clock.should_start_call(True)
    c0 = clock.begin_call()
    assert c0.send_time == 0.0
    assert c0.takeover_at == 2.0
    assert not clock.should_start_call(True)  # only one call in flight

    # Early reply arrives at t=0.5: must NOT take over until t=2.0
    clock.advance_real_time(0.5)
    assert clock.deliver_reply(c0.call_index, RoomPlan(takeover_at=2.0, next_cutoff=1.5))
    assert clock.ready_for_takeover() is None
    assert not clock.frozen

    clock.advance_real_time(1.5)  # now t=2.0
    ready = clock.ready_for_takeover()
    assert ready is not None and ready.call_index == 0
    clock.complete_takeover(ready.plan.next_cutoff)
    assert clock.current_cutoff_s == 1.5  # adapted only to model's next_cutoff

    # Next call at k=1 => s=3.0, takeover at 4.5
    clock.advance_real_time(1.0)  # t=3.0
    assert clock.should_start_call(True)
    c1 = clock.begin_call()
    assert c1.send_time == 3.0
    assert c1.takeover_at == 4.5

    # Late reply: advance 2.5s real time => world freezes at 4.5 with 1.0s freeze duration
    clock.advance_real_time(2.5)
    assert clock.world_time == 4.5
    assert clock.frozen is True
    assert clock.freeze_count == 1
    assert abs(clock.total_freeze_s - 1.0) < 1e-6

    # Reply arrives: unfreezes and takes over at 4.5; cutoff stays 1.5 (never adapts to latency)
    clock.deliver_reply(c1.call_index, RoomPlan(takeover_at=4.5))
    assert clock.frozen is False
    assert clock.ready_for_takeover() is not None
    clock.complete_takeover(None)
    assert clock.current_cutoff_s == 1.5


def test_exact_projection_and_discard_after_takeover():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    # Schedule a movement at t=0.0 and an old event at t=2.5 (after takeover at 2.0)
    plan0 = RoomPlan(
        takeover_at=0.0,
        movements=[ScheduledMovement(at=0.0, actor="PlayerBody", entry="move_to", target="IronDoor")],
        events=[
            ScheduledEvent(at=1.0, kind="set_state", payload={"object": "JailerSlate", "state": "glinting"}),
            ScheduledEvent(at=2.5, kind="set_state", payload={"object": "JailerSlate", "state": "stale_old_plan"}),
        ],
    )
    sim.apply_takeover(plan0)

    # Project to s + c = 2.0
    proj_board, proj_moves, committed = sim.project_to(2.0)
    assert proj_board.objects["JailerSlate"]["state"] == "glinting"
    assert len(committed) >= 2

    # Advance live sim to 2.0: must match projection identically
    sim.advance_to(2.0)
    assert sim.board.find_actor("PlayerBody") == proj_board.find_actor("PlayerBody")
    assert sim.board.objects["JailerSlate"]["state"] == proj_board.objects["JailerSlate"]["state"]

    # Takeover at 2.0 discards the old event at 2.5
    plan1 = RoomPlan(
        takeover_at=2.0,
        events=[ScheduledEvent(at=2.5, kind="set_state", payload={"object": "JailerSlate", "state": "new_plan"})],
    )
    sim.apply_takeover(plan1)
    sim.advance_to(3.0)
    assert sim.board.objects["JailerSlate"]["state"] == "new_plan"


def test_atomic_room_change_no_leaking_entities():
    world = LockstepWorld("13_lockstep", _load_level)
    src = world.rooms["13_lockstep"]
    # Anchor a mark to PlayerBody in source room to verify it is dropped on transfer.
    src._apply_one_off(
        ScheduledEvent(at=0.0, kind="mark", payload={"id": "p_mark", "mark": "danger", "shape": "radius", "anchor": "PlayerBody", "radius": 1}),
        record_for_display=True,
    )
    assert "p_mark" in src.active_marks

    ok = world.change_room("PlayerBody", "lockstep_medusa", note="entered hall")
    assert ok is True
    dst = world.rooms["lockstep_medusa"]

    # Strict single-room invariant: PlayerBody is in dst and NOT in src.
    assert src.board.find_actor("PlayerBody") is None
    assert dst.board.find_actor("PlayerBody") is not None
    assert "p_mark" not in src.active_marks
    assert any(n.get("name") == "actor_left_room" and n.get("actor") == "PlayerBody" for n in src.inbox)
    assert any(n.get("name") == "actor_arrived" and n.get("actor") == "PlayerBody" for n in dst.inbox)
    # Rat from 13_lockstep never appears in lockstep_medusa.
    assert dst.board.find_actor("Rat") is None


def test_anchored_mark_follows_actor_position_and_facing():
    sim = RoomSim("lockstep_medusa", _load_level("lockstep_medusa"))
    medusa_start = sim.board.find_actor("Medusa")
    assert medusa_start is not None

    sim._apply_one_off(
        ScheduledEvent(at=0.0, kind="mark", payload={"id": "medusa_gaze", "mark": "gaze_cone", "anchor": "Medusa"}),
        record_for_display=True,
    )
    tiles_before = set(sim.active_marks["medusa_gaze"].tiles)
    assert tiles_before

    # Move Medusa one tile south => facing becomes (1, 0) and cone tiles shift with her.
    dst = (medusa_start[0] + 1, medusa_start[1])
    sim.board.move_actor("Medusa", dst)
    sim.advance_to(0.1)
    tiles_after = set(sim.active_marks["medusa_gaze"].tiles)
    assert tiles_after != tiles_before
    # Grid contains DangerMark ONLY on tiles_after (no stale tiles left behind).
    grid_marks = set(sim.board.find_positions("DangerMark"))
    assert grid_marks == tiles_after


def test_notice_edge_triggering_with_hysteresis():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    # Place PlayerBody far from Rat, then move adjacent, stay adjacent, move away beyond hysteresis, return.
    rat_pos = sim.board.find_actor("Rat")
    assert rat_pos is not None
    sim.board.move_actor("PlayerBody", (rat_pos[0] + 3, rat_pos[1]))
    sim.advance_to(0.1)
    sim.drain_inbox()

    # Move adjacent (dist == 1 <= threshold 1): fires once
    sim.board.move_actor("PlayerBody", (rat_pos[0] + 1, rat_pos[1]))
    n1 = sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.2)
    assert any(n["name"] == "actor_adjacent" for n in n1)

    # Still adjacent: does NOT re-fire
    n2 = sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.3)
    assert not any(n["name"] == "actor_adjacent" for n in n2)

    # Move to dist == 2 (within threshold + hysteresis = 2): still armed, does NOT reset
    sim.board.move_actor("PlayerBody", (rat_pos[0] + 2, rat_pos[1]))
    sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.4)
    sim.board.move_actor("PlayerBody", (rat_pos[0] + 1, rat_pos[1]))
    n3 = sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.5)
    assert not any(n["name"] == "actor_adjacent" for n in n3)

    # Move to dist == 3 (> threshold + hysteresis): resets; returning to dist == 1 fires again
    sim.board.move_actor("PlayerBody", (rat_pos[0] + 3, rat_pos[1]))
    sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.6)
    sim.board.move_actor("PlayerBody", (rat_pos[0] + 1, rat_pos[1]))
    n4 = sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.7)
    assert any(n["name"] == "actor_adjacent" for n in n4)


def test_library_resolution_from_realm_and_outcomes():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    for name in ("move_to", "move_away", "follow", "wander", "carry", "hold", "scurry", "slither", "dash", "leap"):
        assert name in sim.library
    # Test leap (jump base) and scurry (away base with realm outcome name)
    rat_before = sim.board.find_actor("Rat")
    sim.apply_takeover(RoomPlan(
        takeover_at=0.0,
        movements=[ScheduledMovement(at=0.0, actor="Rat", entry="leap", target="PlayerBody")],
    ))
    sim.advance_to(1.0)
    assert sim.board.find_actor("Rat") != rat_before
    assert any(item.get("kind") == "outcome" and item.get("outcome") == "landed" for item in sim.inbox)


def test_arrow_step_cancels_open_command_and_uses_diagonal_timing():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.enqueue_command("PlayerBody", "walk to the door and pry it")
    sim.drain_inbox()

    # Diagonal step takes 2x Speed (1.0 * 2.0 = 2000ms) and cancels open command
    res = sim.instant_step("PlayerBody", [1, 1])
    assert res["ok"] is True
    assert res["cooldown_ms"] == 2000
    assert "PlayerBody" not in sim.open_commands
    assert any(
        item.get("kind") == "outcome" and item.get("outcome") == "cancelled by the player's step"
        for item in sim.inbox
    )


def test_closing_lines_derived_from_state_and_only_narration_shown():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.apply_takeover(RoomPlan(
        takeover_at=0.0,
        events=[
            ScheduledEvent(at=0.1, kind="set_state", payload={"object": "PlayerBody", "state": "ControlledBy: Player 1; health: 11/15"}),
            ScheduledEvent(at=0.1, kind="set_state", payload={"object": "Inventory", "state": "ControlledBy: Player 1; iron crowbar (summoned by Player 1)"}),
            ScheduledEvent(at=0.2, kind="narrate", payload={"salience": "normal", "text": "You summon a heavy iron crowbar."}),
        ],
    ))
    sim.advance_to(0.5)
    narr = sim.player_narrations["PlayerBody"]
    assert "You summon a heavy iron crowbar." in narr
    assert "Health: 11/15" in narr
    assert "Inventory: iron crowbar (summoned by Player 1)" in narr
    # Outcomes / notices in inbox never leak into player_narrations
    sim.inbox.append({"kind": "outcome", "actor": "PlayerBody", "outcome": "INTERNAL_ONLY_OUTCOME"})
    assert "INTERNAL_ONLY_OUTCOME" not in sim.player_narrations["PlayerBody"]


def test_lockstep_api_session_start_step_and_command():
    import core.main as main_mod
    assert is_lockstep_level(_load_level("13_lockstep"))
    client = TestClient(main_mod.app)
    r_create = client.post("/sessions", json={})
    assert r_create.status_code == 200
    sid = r_create.json()["session_id"]
    mid = r_create.json()["member_id"]
    headers = {"X-Member-Id": mid}

    r_start = client.post(f"/sessions/{sid}/start", params={"starting_level": "13_lockstep", "use_mock": "true"}, headers=headers)
    assert r_start.status_code == 200
    st = r_start.json()
    assert st["level_name"] == "13_lockstep"
    assert st["lockstep_mode"] is True
    assert st["primitives_mode"] is True
    assert "Health: 15/15" in st["narrative"]
    assert "Inventory: empty" in st["narrative"]

    r_cmd = client.post(f"/sessions/{sid}/command", json={"command": "summon a crowbar"}, headers=headers)
    assert r_cmd.status_code == 200
    assert r_cmd.json()["queued_commands"] == ["summon a crowbar"]

    r_step = client.post(f"/sessions/{sid}/step", json={"direction": "w"}, headers=headers)
    assert r_step.status_code == 200
    assert r_step.json()["step_blocked"] is False
    assert r_step.json()["step_cooldown_ms"] == 1000
    assert r_step.json()["queued_commands"] == []  # arrow step cancelled the open command

    client.delete(f"/sessions/{sid}", headers=headers)
