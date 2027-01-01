"""Focused unit and API tests for the clean hybrid lockstep engine."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from core.engine.lockstep import is_lockstep_level
from core.engine.lockstep.clock import LockstepConfig, WorldClock
from core.engine.lockstep.model_call import parse_room_plan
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


def test_dormant_arrow_step_instant_with_no_call():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    assert sim.clock.is_dormant
    assert not sim.clock.should_start_call(True)

    before = sim.board.find_actor("PlayerBody")
    res = sim.handle_arrow_step("PlayerBody", "w")
    assert res["ok"] is True
    assert res["queued"] is False
    assert sim.board.find_actor("PlayerBody") == (before[0], before[1] - 1)
    # Still dormant with no wake trigger and no model call scheduled.
    assert sim.clock.is_dormant
    assert not sim.has_wake_trigger()
    assert not sim.clock.should_start_call(True)


def test_notice_wakes_at_w_with_takeover_at_w_plus_c():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.clock.advance_real_time(4.2)  # player explores while dormant until w = 4.2
    rat_pos = sim.board.find_actor("Rat")
    assert rat_pos is not None
    # Step adjacent to Rat so realm notice 'actor_adjacent' fires at w = 4.2
    sim.board.move_actor("PlayerBody", (rat_pos[0] + 2, rat_pos[1]))
    sim.drain_inbox()
    res = sim.handle_arrow_step("PlayerBody", "n")
    assert res["ok"] is True
    assert sim.has_wake_trigger()

    sim.clock.wake(sim.clock.world_time)
    assert sim.clock.is_scheduled
    assert sim.clock.should_start_call(True)
    c0 = sim.clock.begin_call()
    assert abs(c0.send_time - 4.2) < 1e-6
    assert abs(c0.takeover_at - 6.2) < 1e-6
    assert abs(c0.next_send_at - 7.2) < 1e-6


def test_scheduled_arrow_queued_and_applied_at_takeover_not_instantly():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.clock.wake(0.0)
    before = sim.board.find_actor("PlayerBody")
    assert before is not None

    res = sim.handle_arrow_step("PlayerBody", "w")
    assert res["ok"] is True
    assert res["queued"] is True
    # Position has NOT changed yet!
    assert sim.board.find_actor("PlayerBody") == before
    assert "PlayerBody" in sim.queued_steps

    call = sim.clock.begin_call()  # s=0.0, takeover_at=2.0
    bound = sim.bind_queued_steps_to_takeover(call.takeover_at)
    assert len(bound) == 1

    # Exact projection to s + c includes the queued step at takeover!
    proj_board, _, _ = sim.project_to(call.takeover_at, extra_events=bound)
    assert proj_board.find_actor("PlayerBody") == (before[0], before[1] - 1)

    # Before takeover (t=1.0), live board still has player at before.
    sim.clock.advance_real_time(1.0)
    sim.advance_to(sim.clock.world_time)
    assert sim.board.find_actor("PlayerBody") == before

    # At takeover (t=2.0), queued step executes atomically.
    sim.clock.deliver_reply(call.call_index, RoomPlan(takeover_at=call.takeover_at, open=True))
    sim.clock.advance_real_time(1.0)
    ready = sim.clock.ready_for_takeover()
    assert ready is not None
    sim.apply_takeover(ready.plan, bound_steps=bound)
    sim.advance_to(sim.clock.world_time)
    assert sim.board.find_actor("PlayerBody") == (before[0], before[1] - 1)
    assert "PlayerBody" not in sim.queued_steps


def test_sleep_on_nothing_open_stops_sends():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.clock.wake(0.0)
    call = sim.clock.begin_call()
    plan = parse_room_plan(json.dumps({"movements": [], "events": [], "done_commands": [], "open": False}), call.takeover_at)
    assert plan.open is False
    sim.clock.deliver_reply(call.call_index, plan)
    sim.clock.advance_real_time(2.0)
    sim.apply_takeover(plan)
    sim.advance_to(sim.clock.world_time)
    slept = sim.maybe_sleep(plan.open)
    assert slept is True
    assert sim.clock.is_dormant
    # Advancing further does NOT trigger any scheduled send.
    sim.clock.advance_real_time(10.0)
    assert not sim.clock.should_start_call(True)


def test_inbox_requeued_after_failed_call():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.enqueue_command("PlayerBody", "summon a crowbar")
    sent = sim.drain_inbox()
    assert len(sent) == 1
    assert sim.inbox == []

    # Simulate another notice arriving while the failed call was in flight
    sim.inbox.append({"kind": "notice", "name": "actor_adjacent", "actor": "PlayerBody", "other": "Rat", "at": 1.0})
    sim.requeue_inbox(sent)
    assert len(sim.inbox) == 2
    assert sim.inbox[0]["kind"] == "command"
    assert sim.inbox[1]["kind"] == "notice"


def test_429_freeze_bounded_by_next_send():
    cfg = LockstepConfig(period_s=3.0, cutoff_default_s=2.0, cutoff_min_s=1.5, cutoff_max_s=2.8)
    clock = WorldClock(cfg)
    clock.wake(0.0)
    c0 = clock.begin_call()  # s=0.0, takeover=2.0, next_send=3.0 => max freeze budget = 1.0s

    # Advance 2.5s => frozen 0.5s, still within P - c (1.0s)
    clock.advance_real_time(2.5)
    assert clock.frozen is True
    assert clock.world_time == 2.0
    assert not clock.freeze_exceeded_next_send()

    # Advance another 0.5s => frozen 1.0s == P - c => freeze_exceeded_next_send() is True!
    clock.advance_real_time(0.5)
    assert clock.freeze_exceeded_next_send() is True
    assert abs(clock.max_freeze_s - 1.0) < 1e-6

    # Skip failed call: unfreezes and allows next send at s + P (3.0)
    clock.deliver_reply(c0.call_index, RoomPlan(takeover_at=c0.takeover_at, open=True), failed=True)
    clock.complete_takeover(None)
    assert clock.frozen is False
    clock.advance_real_time(1.0)  # world_time reaches 3.0
    assert clock.should_start_call(True)


def test_takeover_early_wait_and_late_freeze():
    cfg = LockstepConfig(period_s=3.0, cutoff_default_s=2.0, cutoff_min_s=1.5, cutoff_max_s=2.8)
    clock = WorldClock(cfg)
    clock.wake(0.0)

    assert clock.should_start_call(True)
    c0 = clock.begin_call()
    assert c0.send_time == 0.0
    assert c0.takeover_at == 2.0
    assert not clock.should_start_call(True)

    clock.advance_real_time(0.5)
    assert clock.deliver_reply(c0.call_index, RoomPlan(takeover_at=2.0, next_cutoff=1.5))
    assert clock.ready_for_takeover() is None
    assert not clock.frozen

    clock.advance_real_time(1.5)
    ready = clock.ready_for_takeover()
    assert ready is not None and ready.call_index == 0
    clock.complete_takeover(ready.plan.next_cutoff)
    assert clock.current_cutoff_s == 1.5

    clock.advance_real_time(1.0)
    assert clock.should_start_call(True)
    c1 = clock.begin_call()
    assert c1.send_time == 3.0
    assert c1.takeover_at == 4.5

    clock.advance_real_time(2.0)
    assert clock.world_time == 4.5
    assert clock.frozen is True
    assert clock.freeze_count == 1
    assert abs(clock.total_freeze_s - 0.5) < 1e-6

    clock.deliver_reply(c1.call_index, RoomPlan(takeover_at=4.5))
    assert clock.frozen is False
    assert clock.ready_for_takeover() is not None
    clock.complete_takeover(None)
    assert clock.current_cutoff_s == 1.5


def test_exact_projection_and_discard_after_takeover():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.clock.wake(0.0)
    plan0 = RoomPlan(
        takeover_at=0.0,
        movements=[ScheduledMovement(at=0.0, actor="PlayerBody", entry="move_to", target="IronDoor")],
        events=[
            ScheduledEvent(at=1.0, kind="set_state", payload={"object": "JailerSlate", "state": "glinting"}),
            ScheduledEvent(at=2.5, kind="set_state", payload={"object": "JailerSlate", "state": "stale_old_plan"}),
        ],
    )
    sim.apply_takeover(plan0)

    proj_board, _, committed = sim.project_to(2.0)
    assert proj_board.objects["JailerSlate"]["state"] == "glinting"
    assert len(committed) >= 2

    sim.advance_to(2.0)
    assert sim.board.find_actor("PlayerBody") == proj_board.find_actor("PlayerBody")
    assert sim.board.objects["JailerSlate"]["state"] == proj_board.objects["JailerSlate"]["state"]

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
    src._apply_one_off(
        ScheduledEvent(at=0.0, kind="mark", payload={"id": "p_mark", "mark": "danger", "shape": "radius", "anchor": "PlayerBody", "radius": 1}),
        record_for_display=True,
    )
    assert "p_mark" in src.active_marks

    ok = world.change_room("PlayerBody", "lockstep_medusa", note="entered hall")
    assert ok is True
    dst = world.rooms["lockstep_medusa"]
    assert src.board.find_actor("PlayerBody") is None
    assert dst.board.find_actor("PlayerBody") is not None
    assert "p_mark" not in src.active_marks
    assert any(n.get("name") == "actor_left_room" and n.get("actor") == "PlayerBody" for n in src.inbox)
    assert any(n.get("name") == "actor_arrived" and n.get("actor") == "PlayerBody" for n in dst.inbox)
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

    dst = (medusa_start[0] + 1, medusa_start[1])
    sim.board.move_actor("Medusa", dst)
    sim.advance_to(0.1)
    tiles_after = set(sim.active_marks["medusa_gaze"].tiles)
    assert tiles_after != tiles_before
    assert set(sim.board.find_positions("DangerMark")) == tiles_after


def test_notice_edge_triggering_with_hysteresis():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    rat_pos = sim.board.find_actor("Rat")
    assert rat_pos is not None
    sim.board.move_actor("PlayerBody", (rat_pos[0] + 3, rat_pos[1]))
    sim.advance_to(0.1)
    sim.drain_inbox()

    sim.board.move_actor("PlayerBody", (rat_pos[0] + 1, rat_pos[1]))
    n1 = sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.2)
    assert any(n["name"] == "actor_adjacent" for n in n1)

    n2 = sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.3)
    assert not any(n["name"] == "actor_adjacent" for n in n2)

    sim.board.move_actor("PlayerBody", (rat_pos[0] + 2, rat_pos[1]))
    sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.4)
    sim.board.move_actor("PlayerBody", (rat_pos[0] + 1, rat_pos[1]))
    n3 = sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.5)
    assert not any(n["name"] == "actor_adjacent" for n in n3)

    sim.board.move_actor("PlayerBody", (rat_pos[0] + 3, rat_pos[1]))
    sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.6)
    sim.board.move_actor("PlayerBody", (rat_pos[0] + 1, rat_pos[1]))
    n4 = sim.notice_tracker.evaluate(sim.board, sim.notice_rules, sim.active_marks, 0.7)
    assert any(n["name"] == "actor_adjacent" for n in n4)


def test_library_resolution_from_realm_and_outcomes():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    for name in ("move_to", "move_away", "follow", "wander", "carry", "hold", "scurry", "slither", "dash", "leap"):
        assert name in sim.library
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
    assert st["lockstep_phase"] == "dormant"
    assert "Health: 15/15" in st["narrative"]
    assert "Inventory: empty" in st["narrative"]

    # Dormant arrow step applies immediately
    r_step = client.post(f"/sessions/{sid}/step", json={"direction": "w"}, headers=headers)
    assert r_step.status_code == 200
    assert r_step.json()["step_blocked"] is False
    assert r_step.json()["step_cooldown_ms"] == 1000

    # Typed command enters inbox for wake
    r_cmd = client.post(f"/sessions/{sid}/command", json={"command": "summon a crowbar"}, headers=headers)
    assert r_cmd.status_code == 200
    assert r_cmd.json()["queued_commands"] == ["summon a crowbar"]

    client.delete(f"/sessions/{sid}", headers=headers)
