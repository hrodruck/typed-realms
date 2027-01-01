"""Focused unit and API tests for the clean hybrid lockstep engine (alarm + wake questions)."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from core.engine.lockstep import is_lockstep_level
from core.engine.lockstep.clock import LockstepConfig, WorldClock
from core.engine.lockstep.model_call import parse_room_plan, parse_wake_question_answers
from core.engine.lockstep.sim import (
    LockstepWorld,
    RoomPlan,
    RoomSim,
    ScheduledEvent,
    ScheduledMovement,
)
from core.prompts.lockstep_prompt import build_lockstep_prompt, build_wake_question_prompt

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"


def _load_level(name: str) -> dict:
    return json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def test_alarm_after_n_seconds_wakes_at_exact_world_time():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.clock.wake(0.0)
    call = sim.clock.begin_call()  # s=0.0, takeover=2.0
    plan = parse_room_plan(json.dumps({"movements": [], "events": [], "done_commands": [], "next_judgment": 4.5}), call.takeover_at)
    assert plan.next_judgment_mode == "after"
    assert plan.alarm_delay_s == 4.5

    sim.clock.deliver_reply(call.call_index, plan)
    sim.clock.advance_real_time(2.0)  # world_time = 2.0
    sim.apply_takeover(plan)
    slept = sim.apply_next_judgment(plan)
    assert slept is True
    assert sim.clock.is_dormant
    assert abs(sim.clock.alarm_at - 6.5) < 1e-6

    # Before 6.5: alarm not due
    sim.clock.advance_real_time(4.4)
    assert not sim.clock.alarm_due()
    # At 6.5: alarm fires and wakes at w = 6.5
    sim.clock.advance_real_time(0.1)
    assert sim.clock.alarm_due()
    sim.clock.wake(sim.clock.world_time)
    assert sim.clock.is_scheduled
    assert sim.clock.alarm_at is None
    assert abs(sim.clock.next_send_time() - 6.5) < 1e-6


def test_next_judgment_never_sleeps_and_missing_defaults_to_now():
    # Missing field defaults safely to "now"
    p_missing = parse_room_plan(json.dumps({"movements": [], "events": []}), 2.0)
    assert p_missing.next_judgment_mode == "now"

    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.clock.wake(0.0)
    call = sim.clock.begin_call()
    sim.clock.deliver_reply(call.call_index, p_missing)
    sim.clock.advance_real_time(2.0)
    sim.apply_takeover(p_missing)
    assert sim.apply_next_judgment(p_missing) is False
    assert sim.clock.is_scheduled

    # "never" sleeps with no alarm
    sim.clock.advance_real_time(1.0)
    call2 = sim.clock.begin_call()
    p_never = parse_room_plan(json.dumps({"movements": [], "events": [], "next_judgment": "never"}), call2.takeover_at)
    assert p_never.next_judgment_mode == "never"
    sim.clock.deliver_reply(call2.call_index, p_never)
    sim.clock.advance_real_time(2.0)
    sim.apply_takeover(p_never)
    assert sim.apply_next_judgment(p_never) is True
    assert sim.clock.is_dormant
    assert sim.clock.alarm_at is None
    sim.clock.advance_real_time(20.0)
    assert not sim.clock.alarm_due()
    assert not sim.clock.should_start_call(True)


def test_wake_questions_only_on_change_throttled_yes_wakes_and_temp_replaces():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    assert "Is any player in danger?" in sim.standing_questions

    # Initially no state change since init => should NOT check questions
    assert not sim.should_check_questions(0.0)

    # Move player while dormant (state_revision increments) => check eligible at t=0.0
    sim.handle_arrow_step("PlayerBody", "w")
    assert sim.should_check_questions(0.0)
    sim.record_question_check(0.0)

    # A check that failed does not mark the revision: retried once the throttle interval elapsed
    assert sim.should_check_questions(5.0)
    sim.confirm_question_check(sim.state_revision)

    # No new change => does NOT re-check even after throttle interval
    assert not sim.should_check_questions(5.0)

    # Another change within throttle (< 3.0s) => throttled
    sim.clock.advance_real_time(1.5)
    sim.handle_arrow_step("PlayerBody", "e")
    assert not sim.should_check_questions(1.5)
    # After interval (>= 3.0s) => eligible again
    assert sim.should_check_questions(3.0)

    # Parse a yes answer and confirm it wakes as a watch wake reason, not an inbox event
    qs = sim.all_wake_questions()
    q_prompt = build_wake_question_prompt(room_id=sim.room_id, board=sim.board, questions=qs)
    assert "## Behaviors" not in q_prompt
    matched = parse_wake_question_answers(json.dumps({"answers": [True]}), qs)
    assert matched == ["Is any player in danger?"]
    for q in matched:
        sim.add_wake_reason({"kind": "watch", "question": q})
    assert sim.has_wake_trigger()
    assert sim.drain_inbox() == []
    assert sim.drain_wake_reasons() == [{"kind": "watch", "question": "Is any player in danger?"}]

    # Temporary watch questions replace old ones
    p1 = parse_room_plan(json.dumps({"watch": ["Did the rat enter a corner?"], "next_judgment": "now"}), 5.0)
    sim.apply_takeover(p1)
    assert sim.temp_questions == ["Did the rat enter a corner?"]
    assert len(sim.all_wake_questions()) == 2

    p2 = parse_room_plan(json.dumps({"watch": ["Is the door open?"], "next_judgment": "now"}), 8.0)
    sim.apply_takeover(p2)
    assert sim.temp_questions == ["Is the door open?"]


def test_cancel_narration_inbox_format_and_prompt_placement():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.clock.wake(0.0)
    sim.enqueue_command("PlayerBody", "walk to the iron door and inspect it")
    sim.drain_inbox()

    res = sim.handle_arrow_step("PlayerBody", "w")
    assert res["ok"] is True and res["queued"] is True
    assert "PlayerBody" not in sim.open_commands

    interrupted = [item for item in sim.inbox if item.get("kind") == "command_interrupted"]
    assert len(interrupted) == 1
    assert interrupted[0]["command"] == "walk to the iron door and inspect it"
    assert interrupted[0]["reason"] == "cancelled by the player's step"

    prompt = build_lockstep_prompt(
        room_id=sim.room_id,
        level_data=sim.level_data,
        library=sim.library,
        mark_specs=sim.mark_specs,
        send_time=3.0,
        takeover_at=5.0,
        horizon_end=14.0,
        cutoff_min=1.5,
        cutoff_max=2.8,
        projected_board=sim.board,
        projected_movements={},
        committed_in_window=[],
        recent_events=[],
        open_commands=[],
        inbox=sim.inbox,
    )
    # Verify inbox appears prominently before projected_state_at_takeover in Current Call
    idx_inbox = prompt.index('"inbox":')
    idx_state = prompt.index('"projected_state_at_takeover":')
    assert idx_inbox < idx_state
    assert '"kind": "command_interrupted"' in prompt
    assert 'cancelled by the player' in prompt


def test_dormant_arrow_step_instant_with_no_call():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    assert sim.clock.is_dormant
    assert not sim.clock.should_start_call(True)

    before = sim.board.find_actor("PlayerBody")
    res = sim.handle_arrow_step("PlayerBody", "w")
    assert res["ok"] is True
    assert res["queued"] is False
    assert sim.board.find_actor("PlayerBody") == (before[0], before[1] - 1)
    assert sim.clock.is_dormant
    assert not sim.has_wake_trigger()
    assert not sim.clock.should_start_call(True)


def test_notice_wakes_at_w_with_takeover_at_w_plus_c():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.clock.advance_real_time(4.2)
    rat_pos = sim.board.find_actor("Rat")
    assert rat_pos is not None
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
    assert res["ok"] is True and res["queued"] is True
    assert sim.board.find_actor("PlayerBody") == before

    call = sim.clock.begin_call()
    bound = sim.bind_queued_steps_to_takeover(call.takeover_at)
    proj_board, _, _ = sim.project_to(call.takeover_at, extra_events=bound)
    assert proj_board.find_actor("PlayerBody") == (before[0], before[1] - 1)

    sim.clock.advance_real_time(1.0)
    sim.advance_to(sim.clock.world_time)
    assert sim.board.find_actor("PlayerBody") == before

    sim.clock.deliver_reply(call.call_index, RoomPlan(takeover_at=call.takeover_at, next_judgment_mode="now"))
    sim.clock.advance_real_time(1.0)
    ready = sim.clock.ready_for_takeover()
    assert ready is not None
    sim.apply_takeover(ready.plan, bound_steps=bound)
    sim.advance_to(sim.clock.world_time)
    assert sim.board.find_actor("PlayerBody") == (before[0], before[1] - 1)
    assert "PlayerBody" not in sim.queued_steps


def test_inbox_requeued_after_failed_call():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.enqueue_command("PlayerBody", "summon a crowbar")
    sent = sim.drain_inbox()
    assert len(sent) == 1
    sim.inbox.append({"kind": "notice", "name": "actor_adjacent", "actor": "PlayerBody", "other": "Rat", "at": 1.0})
    sim.requeue_inbox(sent)
    assert [x["kind"] for x in sim.inbox] == ["command", "notice"]


def test_429_freeze_bounded_by_next_send():
    cfg = LockstepConfig(period_s=3.0, cutoff_default_s=2.0, cutoff_min_s=1.5, cutoff_max_s=2.8)
    clock = WorldClock(cfg)
    clock.wake(0.0)
    c0 = clock.begin_call()
    clock.advance_real_time(2.5)
    assert clock.frozen is True and not clock.freeze_exceeded_next_send()
    clock.advance_real_time(0.5)
    assert clock.freeze_exceeded_next_send() is True
    assert abs(clock.max_freeze_s - 1.0) < 1e-6


def test_takeover_early_wait_and_late_freeze():
    cfg = LockstepConfig(period_s=3.0, cutoff_default_s=2.0, cutoff_min_s=1.5, cutoff_max_s=2.8)
    clock = WorldClock(cfg)
    clock.wake(0.0)
    c0 = clock.begin_call()
    clock.advance_real_time(0.5)
    clock.deliver_reply(c0.call_index, RoomPlan(takeover_at=2.0, next_cutoff=1.5))
    assert clock.ready_for_takeover() is None
    clock.advance_real_time(1.5)
    ready = clock.ready_for_takeover()
    assert ready is not None
    clock.complete_takeover(ready.plan.next_cutoff)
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
    proj_board, _, _ = sim.project_to(2.0)
    sim.advance_to(2.0)
    assert sim.board.find_actor("PlayerBody") == proj_board.find_actor("PlayerBody")
    assert sim.board.objects["JailerSlate"]["state"] == "glinting"
    sim.apply_takeover(RoomPlan(takeover_at=2.0, events=[ScheduledEvent(at=2.5, kind="set_state", payload={"object": "JailerSlate", "state": "new_plan"})]))
    sim.advance_to(3.0)
    assert sim.board.objects["JailerSlate"]["state"] == "new_plan"


def test_atomic_room_change_no_leaking_entities():
    world = LockstepWorld("13_lockstep", _load_level)
    src = world.rooms["13_lockstep"]
    src._apply_one_off(
        ScheduledEvent(at=0.0, kind="mark", payload={"id": "p_mark", "mark": "danger", "shape": "radius", "anchor": "PlayerBody", "radius": 1}),
        record_for_display=True,
    )
    assert world.change_room("PlayerBody", "lockstep_medusa", note="entered hall") is True
    dst = world.rooms["lockstep_medusa"]
    assert src.board.find_actor("PlayerBody") is None
    assert "PlayerBody" not in src.board.objects
    assert "PlayerBody" in dst.board.objects
    assert dst.board.find_actor("PlayerBody") is None
    assert any(item.get("name") == "actor_arrived" and item.get("note") == "entered hall" for item in dst.inbox)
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
    sim.board.move_actor("Medusa", (medusa_start[0] + 1, medusa_start[1]))
    sim.advance_to(0.1)
    tiles_after = set(sim.active_marks["medusa_gaze"].tiles)
    assert tiles_after != tiles_before
    assert set(sim.board.find_positions("DangerMark")) == tiles_after


def test_closing_lines_owned_by_model_and_updatable_without_narration():
    sim = RoomSim("13_lockstep", _load_level("13_lockstep"))
    sim.apply_takeover(RoomPlan(
        takeover_at=0.0,
        events=[
            ScheduledEvent(at=0.1, kind="set_state", payload={"object": "PlayerBody", "state": "ControlledBy: Player 1; health: 11/15"}),
            ScheduledEvent(at=0.1, kind="set_state", payload={"object": "Inventory", "state": "ControlledBy: Player 1; iron crowbar (summoned by Player 1)"}),
            ScheduledEvent(at=0.2, kind="narrate", payload={"salience": "normal", "text": "You summon a heavy iron crowbar."}),
            ScheduledEvent(at=0.3, kind="closing_status", payload={"text": "Health: You 11/15\nInventory: iron crowbar (summoned by Player 1)"}),
        ],
    ))
    sim.advance_to(0.5)
    narr = sim.displayed_narrative("PlayerBody")
    assert "You summon a heavy iron crowbar." in narr
    assert "Health: You 11/15" in narr and "Inventory: iron crowbar (summoned by Player 1)" in narr


def test_lockstep_api_session_start_step_and_command():
    import core.main as main_mod
    assert is_lockstep_level(_load_level("13_lockstep"))
    client = TestClient(main_mod.app)
    r_create = client.post("/sessions", json={})
    sid, mid = r_create.json()["session_id"], r_create.json()["member_id"]
    headers = {"X-Member-Id": mid}
    r_start = client.post(f"/sessions/{sid}/start", params={"starting_level": "13_lockstep", "use_mock": "true"}, headers=headers)
    assert r_start.status_code == 200 and r_start.json()["lockstep_phase"] == "dormant"
    r_step = client.post(f"/sessions/{sid}/step", json={"direction": "w"}, headers=headers)
    assert r_step.status_code == 200 and r_step.json()["step_blocked"] is False
    r_state = client.get(f"/sessions/{sid}/state", headers=headers)
    assert r_state.status_code == 200
    state = r_state.json()
    assert state["lockstep_mode"] is True and state["lockstep_phase"] == "dormant"
    assert state["level_name"] == "13_lockstep"
    assert state["grid"] == r_step.json()["grid"]
    assert "PlayerBody" in state["objects"]
    client.delete(f"/sessions/{sid}", headers=headers)
