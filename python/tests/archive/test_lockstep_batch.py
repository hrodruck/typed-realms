import json
from pathlib import Path

from core.engine.lockstep.model_call import parse_room_plan
from core.engine.lockstep.runner import LockstepSessionRunner, _reply_reasoning
from core.engine.lockstep.sim import RoomSim
from core.engine.player_debug import debug_call
from core.levels.repository import LevelRepository
from core.prompts.lockstep_prompt import ENGINE_RULES

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"
ROOMS = ["13_lockstep", "lockstep_medusa", "lockstep_west", "lockstep_east", "lockstep_exit"]


def _load(name):
    return json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _open_neighbor(sim, actor, deltas):
    pos = sim.board.find_actor(actor)
    for d in deltas:
        if sim.board.is_walkable(pos[0] + d[0], pos[1] + d[1], actor, sim.mark_object_keys):
            return d
    raise AssertionError("no open neighbor")


def test_dormant_step_during_cooldown_is_buffered_and_applied_when_cooldown_ends():
    sim = RoomSim("13_lockstep", _load("13_lockstep"))
    assert sim.clock.is_dormant
    d = _open_neighbor(sim, "PlayerBody", [(0, 1), (0, -1), (1, 0), (-1, 0)])
    start = sim.board.find_actor("PlayerBody")
    first = sim.handle_arrow_step("PlayerBody", d)
    assert first["step_result"] == "applied"
    mid = sim.board.find_actor("PlayerBody")
    assert mid != start

    second = sim.handle_arrow_step("PlayerBody", d)
    assert second["step_result"] == "buffered" and second["ok"] is True
    assert sim.board.find_actor("PlayerBody") == mid

    assert sim.apply_due_buffered_steps() is False
    assert sim.board.find_actor("PlayerBody") == mid

    sim.clock.world_time = sim.step_cooldown_until["PlayerBody"] + 0.01
    assert sim.apply_due_buffered_steps() is True
    end = sim.board.find_actor("PlayerBody")
    assert end == (mid[0] + d[0], mid[1] + d[1])
    assert sim.step_results["PlayerBody"] == {"seq": second["step_seq"], "result": "applied", "reason": ""}


def test_scheduled_arrow_presses_append_ordered_path_walked_at_player_speed():
    sim = RoomSim("13_lockstep", _load("13_lockstep"))
    sim.clock.wake(0.0)
    d = _open_neighbor(sim, "PlayerBody", [(0, 1), (0, -1), (1, 0), (-1, 0)])
    start = sim.board.find_actor("PlayerBody")
    # Enough open tiles ahead for three steps?
    for i in range(1, 4):
        r, c = start[0] + d[0] * i, start[1] + d[1] * i
        if not sim.board.is_walkable(r, c, "PlayerBody", sim.mark_object_keys):
            return
    seqs = []
    for _ in range(3):
        res = sim.handle_arrow_step("PlayerBody", d)
        assert res["queued"] is True and res["step_result"] == "queued"
        seqs.append(res["step_seq"])
    path = sim.queued_steps["PlayerBody"]
    assert len(path) == 3
    assert path[1]["from"] == path[0]["to"] and path[2]["from"] == path[1]["to"]
    end = sim.queued_path_end("PlayerBody")
    assert end["to"] == [start[0] + 3 * d[0], start[1] + 3 * d[1]]
    assert len(sim.player_queued_paths()["PlayerBody"]) == 3

    call = sim.clock.begin_call()
    sim.bind_queued_steps_to_takeover(call.takeover_at)
    t0 = call.takeover_at
    sim.advance_to(t0)
    assert sim.board.find_actor("PlayerBody") == (start[0] + d[0], start[1] + d[1])
    assert len(sim.queued_steps["PlayerBody"]) == 2
    assert sim.step_results["PlayerBody"]["seq"] == seqs[0]

    dur = sim.board.step_duration("PlayerBody", d[0], d[1], 1.0)
    sim.advance_to(t0 + dur * 0.5)
    assert len(sim.queued_steps["PlayerBody"]) == 2
    sim.advance_to(t0 + dur + 0.001)
    assert sim.board.find_actor("PlayerBody") == (start[0] + 2 * d[0], start[1] + 2 * d[1])
    sim.advance_to(t0 + 2 * dur + 0.001)
    assert sim.board.find_actor("PlayerBody") == (start[0] + 3 * d[0], start[1] + 3 * d[1])
    assert "PlayerBody" not in sim.queued_steps
    assert sim.queued_path_end("PlayerBody") is None


def test_reasoning_parsed_recorded_and_not_shown_as_narration():
    raw = json.dumps({
        "reasoning": "The player asked to look around; RandomData 7 is unused.",
        "movements": [],
        "events": [{"at": 1.0, "kind": "narrate", "salience": "normal", "text": "You look around."}],
        "done_commands": [],
        "next_judgment": "never",
    })
    plan = parse_room_plan(raw, 0.0)
    assert plan.reasoning.startswith("The player asked")
    assert _reply_reasoning(raw) == plan.reasoning
    assert all("reasoning" not in ev.payload for ev in plan.events)
    assert '"reasoning"' in ENGINE_RULES.split('"movements"')[0]
    assert "players never see it" in ENGINE_RULES

    rec = debug_call(kind="lockstep_main", command="x", role="r", model="m", prompt="p",
                     response=raw, error=None, latency_ms=1.0, escalated=None, usage=None,
                     reasoning=plan.reasoning)
    assert rec["reasoning"] == plan.reasoning
    plain = debug_call(kind="k", command="x", role="r", model="m", prompt="p",
                       response="", error=None, latency_ms=1.0, escalated=None, usage=None)
    assert "reasoning" not in plain

    sim = RoomSim("13_lockstep", _load("13_lockstep"))
    sim.apply_takeover(plan)
    sim.advance_to(2.0)
    shown = sim.displayed_narrative(sim.player_bodies()[0])
    assert "RandomData 7" not in shown
    assert "You look around." in shown


def test_room_rules_for_grounding_playerview_and_textstyle():
    for name in ROOMS:
        b = _load(name)["Behaviors"]
        keys = list(b)
        assert keys[1] == "Grounding", name
        assert b["Grounding"].startswith("The world holds only what objects and rules describe.")
        assert b["PlayerView"].startswith("End every high and normal narration with two lines:")
        assert b["PlayerView"].endswith("Never include closing lines in ambient narration.")
        assert "TextStyle" in b
        assert "Arrivals" not in b
