import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from core.engine.timeline import (
    CallProfile,
    TimelineConfig,
    TimelineEvent,
    TimelineWorld,
    is_timeline_level,
)
from core.main import app
from core.prompts.timeline_prompt import build_timeline_prompt, parse_timeline_response

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"


def _simple_grid():
    return [["Floor" for _ in range(4)] for _ in range(4)]


def _make_world():
    cfg = TimelineConfig(
        tick_step_s=0.5,
        danger_lead_s=5.0,
        profiles={
            "reacting": CallProfile(cutoff_s=5.0, horizon_s=16.0, refill_threshold_s=8.5, max_completion_tokens=12000),
            "refill": CallProfile(
                cutoff_s=3.0, horizon_s=16.0, refill_threshold_s=8.5, reasoning_effort="low", max_completion_tokens=7000
            ),
        },
    )
    w = TimelineWorld(cfg)
    g = _simple_grid()
    g[1][1] = "Floor;PlayerBody"
    w.add_room(
        "12_timeline",
        objects={"PlayerBody": {"z_index": 500, "in_grid": True, "state": "Healthy (15/15)"}},
        grid=g,
        behaviors='{"OneAction": "test"}',
        players={"PlayerBody"},
    )
    w.add_room(
        "timeline_medusa",
        objects={"Medusa": {"z_index": 400, "in_grid": True, "state": "alive"}},
        grid=_simple_grid(),
        behaviors='{"OneAction": "test"}',
        players=set(),
    )
    return w


def _prefill(w, room="12_timeline"):
    w.rooms[room].prefilled = False
    assert w.pick_next_call() == (room, "refill")
    ctx = w.start_call(room, "refill")
    assert ctx.call.prefill
    w.complete_call(ctx.call, [], horizon_until=16.0, returned_at=w.now)
    return ctx


def test_fixed_cutoff_and_level_config():
    cfg = TimelineConfig.from_level(
        {
            "Timeline": {
                "enabled": True,
                "tick_step_s": 0.5,
                "reacting_cutoff_s": 5.0,
                "refill_cutoff_s": 3.0,
                "horizon_s": 16.0,
                "refill_threshold_s": 8.5,
            }
        }
    )
    assert cfg.profiles["reacting"].cutoff_s == 5.0
    assert cfg.profiles["reacting"].max_completion_tokens == 12000
    assert cfg.profiles["refill"].cutoff_s == 3.0
    assert cfg.profiles["refill"].reasoning_effort == "low"


def test_prefill_then_overwrite_cancel_and_batching():
    w = _make_world()
    _prefill(w)
    c1 = w.enqueue_command("12_timeline", "PlayerBody", "look", send_time=0.0)
    c2 = w.overwrite_command("12_timeline", "PlayerBody", "summon crowbar", send_time=0.0)
    assert c1.cancelled and not c2.cancelled

    assert w.pick_next_call() == ("12_timeline", "reacting")
    ctx = w.start_call("12_timeline", "reacting")
    assert [c.text for c in ctx.pending_commands] == ["summon crowbar"]
    assert w.pick_next_call() is None

    w.enqueue_command("12_timeline", "PlayerBody", "open door", send_time=1.0)
    w.enqueue_command("12_timeline", "PlayerBody", "walk north", send_time=1.5)
    w.advance_to(2.0)
    w.complete_call(ctx.call, [], horizon_until=16.0, returned_at=2.0)

    assert w.pick_next_call() == ("12_timeline", "reacting")
    ctx2 = w.start_call("12_timeline", "reacting")
    assert [c.text for c in ctx2.pending_commands] == ["walk north"]
    assert ctx2.pending_commands[0].superseded_count >= 1


def test_merge_from_first_timestamp_and_cutoff_enforcement():
    w = _make_world()
    _prefill(w)
    w.rooms["12_timeline"].schedule = [
        TimelineEvent(id="locked_ev", at=2.0, kind="consequence", actor="Rat", narration="Rat scurries.", grid_delta={"0,0": "Floor;Rat"}),
        TimelineEvent(id="mid_ev", at=5.5, kind="intent", actor="PlayerBody", narration="Before new answer."),
        TimelineEvent(id="old_future", at=7.0, kind="intent", actor="PlayerBody", narration="Old future plan."),
    ]
    w.enqueue_command("12_timeline", "PlayerBody", "wait", send_time=0.0)
    ctx = w.start_call("12_timeline", "reacting")
    assert ctx.cutoff == 5.0
    assert ctx.projected_grid[0][0] == "Floor;Rat"
    assert [e.id for e in ctx.locked_events] == ["locked_ev"]

    # Merging from the answer's first timestamp (6.0) keeps earlier unplayed events (mid_ev at 5.0)
    # and overwrites from 6.0 onward (old_future at 7.0).
    res = w.complete_call(
        ctx.call,
        [
            TimelineEvent(id="bad", at=3.0, kind="intent", actor="PlayerBody", narration="Too early"),
            TimelineEvent(id="good", at=6.0, kind="intent", actor="PlayerBody", narration="On time"),
        ],
        horizon_until=16.0,
        returned_at=1.5,
    )
    assert res.status == "applied"
    assert res.cutoff_violations == 1
    assert [e.id for e in w.rooms["12_timeline"].schedule] == ["locked_ev", "mid_ev", "good"]


def test_late_result_shifts_by_overrun_past_first_timestamp():
    w = _make_world()
    _prefill(w)
    w.enqueue_command("12_timeline", "PlayerBody", "summon knife", send_time=0.0)
    ctx = w.start_call("12_timeline", "reacting")
    assert ctx.cutoff == 5.0
    w.advance_to(6.0)
    res = w.complete_call(
        ctx.call,
        [TimelineEvent(id="e1", at=5.0, kind="intent", actor="PlayerBody", narration="Knife appears")],
        horizon_until=16.0,
        returned_at=6.0,
    )
    assert res.status == "late_shifted" and res.shift_s == 1.0
    assert w.rooms["12_timeline"].schedule[0].at == 6.0


def test_queued_arrival_is_reacting_and_dormant_catch_up_and_no_refill_past_departure():
    w = _make_world()
    _prefill(w)
    w.rooms["12_timeline"].schedule = [
        TimelineEvent(
            id="leave",
            at=1.0,
            kind="intent",
            actor="PlayerBody",
            narration="You step north.",
            ending_status={"NewLevel": "timeline_medusa", "PersistencyKeys": ["PlayerBody"], "MessageToNewLevel": "Player arrived."},
        )
    ]
    w.rooms["12_timeline"].horizon_until = 1.0
    assert w.pick_next_call() is None
    w.advance_to(1.0)
    assert "PlayerBody" not in w.rooms["12_timeline"].players
    assert "PlayerBody" in w.rooms["timeline_medusa"].players
    assert w.pick_next_call() == ("timeline_medusa", "reacting")
    ctx = w.start_call("timeline_medusa", "reacting")
    assert ctx.first_visit is True
    assert ctx.elapsed_dormant_s == 0.0
    assert "PlayerBody" in ctx.projected_objects
    prompt = build_timeline_prompt(ctx)
    assert "CALL MODE: REACTING" in prompt
    assert "This is the first visit to this room; begin from the state shown." in prompt
    assert "dormant for" not in prompt

    # Returning to a previously visited room after time away triggers dormant catch-up.
    w.complete_call(
        ctx.call,
        [
            TimelineEvent(
                id="back",
                at=6.0,
                kind="intent",
                actor="PlayerBody",
                ending_status={"NewLevel": "12_timeline", "PersistencyKeys": ["PlayerBody"]},
            )
        ],
        horizon_until=16.0,
        returned_at=1.0,
    )
    w.advance_to(6.0)
    assert w.pick_next_call() == ("12_timeline", "reacting")
    ctx_back = w.start_call("12_timeline", "reacting")
    assert ctx_back.first_visit is False
    assert ctx_back.elapsed_dormant_s == 5.5
    prompt_back = build_timeline_prompt(ctx_back)
    assert "dormant for 5.5s" in prompt_back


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

    names = ["12_timeline", "timeline_east", "timeline_west", "timeline_medusa", "timeline_exit"]
    loaded = [json.loads((LEVELS_DIR / f"{n}.json").read_text(encoding="utf-8")) for n in names]
    assert loaded[0].get("Entrypoint") is True
    ref = list(loaded[0]["Behaviors"].items())[:25]
    for d in loaded:
        assert is_timeline_level(d) is True
        assert list(d["Behaviors"].items())[:25] == ref
        assert "Every player command yields" in d["Behaviors"]["ActionValidity"]
        assert "only changes rooms when" in d["Behaviors"]["Timeline"]


def test_timeline_session_http_mock_flow():
    client = TestClient(app)
    sid = "tl-test-session-1"
    r_start = client.post(f"/sessions/{sid}/start", params={"starting_level": "12_timeline", "use_mock": "true"})
    assert r_start.status_code == 200
    st0 = r_start.json()
    assert st0["level_name"] == "12_timeline"
    assert st0["multiplayer"] is True
    assert st0["live_clock"] is False
    assert st0["queued"] is False
    assert st0["thinking"] is False

    r_cmd = client.post(
        f"/sessions/{sid}/command",
        params={"use_mock": "true"},
        json={"command": "summon crowbar"},
    )
    assert r_cmd.status_code == 200
    st1 = r_cmd.json()
    # Immediate echo, input stays open
    assert "summon crowbar" in st1["narrative"]
    assert st1["queued"] is False
    assert st1["thinking"] is False
    assert any(d.get("kind") == "queue" for d in (st1.get("debug") or []))

    # Give the background mock model call a moment to complete and attach debug info
    time.sleep(0.3)
    r_state = client.get(f"/sessions/{sid}/state")
    assert r_state.status_code == 200
    st2 = r_state.json()
    assert st2["world_version"] >= st1["world_version"]

    r_close = client.post(f"/sessions/{sid}/close")
    assert r_close.status_code == 200
    assert r_close.json().get("closed") is True
