"""Tests for gated playtest trajectory telemetry (PLAYTEST_TELEMETRY)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

import core.main as api_main
from core.api import multiplayer as mp
from core.logging import llm_interactions, trajectory


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.fixture
def isolated_logs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    logs_dir = tmp_path / "llm_logs"
    monkeypatch.setattr(llm_interactions, "_LLM_LOGS_DIR_OVERRIDE", logs_dir, raising=False)
    monkeypatch.setattr(llm_interactions, "get_llm_logs_dir", lambda: logs_dir)
    monkeypatch.setattr(trajectory, "get_session_log_dir", lambda sid: logs_dir / (sid or "unknown"))
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    trajectory.reset_provenance_cache()
    yield logs_dir
    trajectory.reset_provenance_cache()


def test_telemetry_off_by_default(isolated_logs: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PLAYTEST_TELEMETRY", raising=False)
    assert trajectory.is_telemetry_enabled() is False

    client = TestClient(api_main.app)
    r = client.post("/sessions", json={"source": "playtest", "participant": "p01", "cohort": "c1", "consent": True})
    assert r.status_code == 200
    sid = r.json()["session_id"]
    mid = r.json()["member_id"]
    headers = {"X-Member-Id": mid}

    assert client.post(f"/sessions/{sid}/start?use_mock=true", headers=headers).status_code == 200
    assert client.post(
        f"/sessions/{sid}/command?use_mock=true",
        json={"command": "look around"},
        headers=headers,
    ).status_code == 200
    assert client.get(f"/sessions/{sid}/presence", headers=headers).status_code == 200
    assert client.post(f"/sessions/{sid}/close", headers=headers).status_code == 200

    assert not trajectory.trajectory_path(sid).exists()


def test_telemetry_truthy_values(monkeypatch: pytest.MonkeyPatch):
    for val in ("1", "true", "TRUE", "yes", "On"):
        monkeypatch.setenv("PLAYTEST_TELEMETRY", val)
        assert trajectory.is_telemetry_enabled() is True
    for val in ("", "0", "false", "no", "off"):
        monkeypatch.setenv("PLAYTEST_TELEMETRY", val)
        assert trajectory.is_telemetry_enabled() is False


def test_telemetry_solo_turn_and_lifecycle(isolated_logs: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    client = TestClient(api_main.app)

    tags = {
        "source": "itch",
        "participant": "anon_42",
        "cohort": "dec_magic",
        "consent": True,
        "brief": "v2",
    }
    r = client.post("/sessions", json=tags)
    assert r.status_code == 200
    sid = r.json()["session_id"]
    mid = r.json()["member_id"]
    headers = {"X-Member-Id": mid}

    r_start = client.post(f"/sessions/{sid}/start?use_mock=true", headers=headers)
    assert r_start.status_code == 200

    # Backdate window_opened_at slightly so reaction_ms is deterministically > 0
    entry = api_main._sessions[sid]
    entry["window_opened_at"] = time.time() - 1.5
    entry["last_reaction_window_ms"] = 60000

    r_cmd = client.post(
        f"/sessions/{sid}/command?use_mock=true",
        json={"command": "inspect the door"},
        headers=headers,
    )
    assert r_cmd.status_code == 200

    assert client.get(f"/sessions/{sid}/presence", headers=headers).status_code == 200
    assert client.post(f"/sessions/{sid}/close", headers=headers).status_code == 200

    path = trajectory.trajectory_path(sid)
    assert path.exists()
    records = _read_jsonl(path)
    metas = [rec for rec in records if rec["type"] == "session_meta"]
    turns = [rec for rec in records if rec["type"] == "turn"]
    lifecycles = [rec for rec in records if rec["type"] == "lifecycle"]

    assert len(metas) == 1
    assert records[0]["type"] == "session_meta"
    meta = metas[0]
    assert meta["session_id"] == sid
    assert meta["participant"] == "anon_42"
    assert meta["cohort"] == "dec_magic"
    assert meta["source"] == "itch"
    assert meta["consent"] is True
    assert meta["brief"] == "v2"
    assert "git_commit" in meta
    assert "git_branch" in meta
    assert isinstance(meta["level_hashes"], dict) and meta["level_hashes"]
    assert isinstance(meta["runtime_config"], dict)

    assert len(turns) == 1
    turn_rec = turns[0]
    assert turn_rec["session_id"] == sid
    assert turn_rec["participant"] == "anon_42"
    assert turn_rec["cohort"] == "dec_magic"
    assert turn_rec["source"] == "itch"
    assert turn_rec["consent"] is True
    assert turn_rec["brief"] == "v2"
    assert turn_rec["turn"] >= 1
    assert turn_rec["level"]
    assert turn_rec["trigger"] == "command"
    assert turn_rec["window_ms"] == 60000
    assert isinstance(turn_rec["reaction_ms"], int) and turn_rec["reaction_ms"] >= 1000
    assert turn_rec["timed_out"] is False
    assert turn_rec["commands"] == [
        {"member": "Player", "text": "inspect the door", "reaction_ms": turn_rec["reaction_ms"]}
    ]
    assert isinstance(turn_rec["state_before_sha"], str) and len(turn_rec["state_before_sha"]) == 64
    assert isinstance(turn_rec["state_after_sha"], str) and len(turn_rec["state_after_sha"]) == 64
    assert (isolated_logs / sid / "states" / f"{turn_rec['state_before_sha']}.json").exists()
    assert (isolated_logs / sid / "states" / f"{turn_rec['state_after_sha']}.json").exists()
    assert isinstance(turn_rec["reasoning"], str)
    assert isinstance(turn_rec["player_view"], str) and turn_rec["player_view"]
    assert isinstance(turn_rec["object_updates"], dict)
    assert isinstance(turn_rec["grid_delta"], dict)
    assert turn_rec["has_ended"] is False
    assert turn_rec["has_won"] is False
    assert turn_rec["has_lost"] is False
    assert turn_rec["companion"] is None
    assert turn_rec["queued_input"] is None
    assert "latency_ms" in turn_rec
    assert turn_rec["latency_ms"] is None or isinstance(turn_rec["latency_ms"], (int, float))

    events = [ev["event"] for ev in lifecycles]
    assert "presence" in events
    assert "leave" in events
    for ev in lifecycles:
        assert ev["participant"] == "anon_42"
        assert ev["cohort"] == "dec_magic"
        assert ev["session_id"] == sid


def test_telemetry_timer_timeout_and_mp_pre_merge_commands(
    isolated_logs: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "true")
    client = TestClient(api_main.app)

    r = client.post("/sessions", json={"participant": "anon_mp", "cohort": "coop"})
    sid = r.json()["session_id"]
    host_mid = r.json()["member_id"]
    assert client.post(f"/sessions/{sid}/start?use_mock=true&starting_level=98_magic_template", headers={"X-Member-Id": host_mid}).status_code == 200

    # Join as a second player with a real-looking display name to ensure real names are NEVER logged.
    r_join = client.post(f"/sessions/{sid}/join", json={"name": "AliceRealName"})
    assert r_join.status_code == 200
    guest_mid = r_join.json()["member_id"]

    entry = api_main._sessions[sid]
    base_ts = time.time() - 5.0
    entry["window_opened_at"] = base_ts
    entry["last_reaction_window_ms"] = 30000
    entry["mp_pending"] = {host_mid: "step north", guest_mid: "cast spark"}
    entry["mp_pending_ts"] = {host_mid: base_ts + 1.0, guest_mid: base_ts + 2.5}

    # Drive _mp_tick directly so both pre-merge commands are captured before mp.merged_command collapses them
    state = asyncio.run(api_main._mp_tick(sid, requester=guest_mid, use_mock=True))
    assert state is not None

    # Also exercise a timer-triggered tick (timed_out=True, commands=[], reaction_ms=None)
    entry["chain_pending"] = "wait (no new command from the player this tick; they hold still)"
    entry["mp_pending"] = {}
    entry["mp_pending_ts"] = {}
    state2 = asyncio.run(api_main._mp_tick(sid, requester=None, use_mock=True))
    assert state2 is not None

    # Lifecycle helper for disconnect & tab_hidden
    trajectory.log_lifecycle_event(sid, event="disconnect", turn=entry["turn"], entry=entry, member="Player 2")
    trajectory.log_lifecycle_event(sid, event="tab_hidden", turn=entry["turn"], entry=entry)

    raw_text = trajectory.trajectory_path(sid).read_text(encoding="utf-8")
    assert "AliceRealName" not in raw_text

    records = _read_jsonl(trajectory.trajectory_path(sid))
    turns = [rec for rec in records if rec["type"] == "turn"]
    assert len(turns) == 2

    mp_turn = turns[0]
    assert mp_turn["trigger"] == "command"
    assert mp_turn["timed_out"] is False
    assert mp_turn["window_ms"] == 30000
    assert mp_turn["commands"] == [
        {"member": "Player 1", "text": "step north", "reaction_ms": 1000},
        {"member": "Player 2", "text": "cast spark", "reaction_ms": 2500},
    ]
    assert mp_turn["reaction_ms"] == 2500

    timer_turn = turns[1]
    assert timer_turn["trigger"] == "timer"
    assert timer_turn["timed_out"] is True
    assert timer_turn["reaction_ms"] is None
    assert timer_turn["commands"] == []
    assert timer_turn["queued_input"] == "wait (no new command from the player this tick; they hold still)"

    lifecycles = [rec["event"] for rec in records if rec["type"] == "lifecycle"]
    assert "disconnect" in lifecycles
    assert "tab_hidden" in lifecycles

    # Clean up
    client.post(f"/sessions/{sid}/close", headers={"X-Member-Id": host_mid})


def test_telemetry_write_errors_never_break_gameplay(
    isolated_logs: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "on")
    with patch.object(trajectory, "_append_jsonl", side_effect=OSError("disk full")):
        # Should swallow the error silently
        trajectory.log_turn_trajectory(
            "sess-err",
            entry=None,
            turn=1,
            level="99_level_template",
            trigger="command",
            window_ms=30000,
            reaction_ms=500,
            timed_out=False,
            commands=[],
            state_before_sha=None,
            state_after_sha=None,
            reasoning="",
            player_view="ok",
            object_updates={},
            grid_delta={},
            has_ended=False,
            has_won=False,
            has_lost=False,
        )
        trajectory.log_lifecycle_event("sess-err", event="presence", turn=1)
        trajectory.log_session_meta("sess-err")


def test_session_meta_provenance_git_levels_and_runtime(
    isolated_logs: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    monkeypatch.setenv("RENDER_GIT_COMMIT", "abc123def4567890abc123def4567890abc123de")
    monkeypatch.setenv("RENDER_GIT_BRANCH", "develop")
    monkeypatch.setenv("LLM_PROVIDER", "cerebras")
    monkeypatch.setenv("CEREBRAS_MODEL", "llama-test")
    monkeypatch.setenv("CEREBRAS_REASONING_EFFORT", "low")
    monkeypatch.setenv("CEREBRAS_API_URL", "https://api.cerebras.example/v1")
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_ROUTER", "on")
    trajectory.reset_provenance_cache()

    trajectory.log_session_meta(
        "sess-meta",
        entry={"playtest_tags": {"participant": "p_meta", "cohort": "c_meta", "source": "lab", "consent": True, "brief": "v3"}},
    )
    # Second stamp is a no-op: one header row per session.
    trajectory.log_session_meta("sess-meta")

    records = _read_jsonl(trajectory.trajectory_path("sess-meta"))
    assert len(records) == 1
    meta = records[0]
    assert meta["type"] == "session_meta"
    assert meta["session_id"] == "sess-meta"
    assert meta["participant"] == "p_meta"
    assert meta["cohort"] == "c_meta"
    assert meta["source"] == "lab"
    assert meta["consent"] is True
    assert meta["brief"] == "v3"
    assert meta["git_commit"] == "abc123def4567890abc123def4567890abc123de"
    assert meta["git_branch"] == "develop"

    hashes = meta["level_hashes"]
    assert isinstance(hashes, dict) and hashes
    levels_dir = Path(__file__).resolve().parents[1] / "levels"
    one_tool = levels_dir / "00_prompt_warrior.json"
    import hashlib

    expected = hashlib.sha256(one_tool.read_bytes()).hexdigest()
    assert hashes["00_prompt_warrior"] == expected
    assert "archive" not in hashes
    for stem, digest in hashes.items():
        assert (levels_dir / f"{stem}.json").is_file()
        assert isinstance(digest, str) and len(digest) == 64

    runtime = meta["runtime_config"]
    assert runtime["LLM_PROVIDER"] == "cerebras"
    assert runtime["CEREBRAS_MODEL"] == "llama-test"
    assert runtime["CEREBRAS_REASONING_EFFORT"] == "low"
    assert runtime["CEREBRAS_API_URL"] == "https://api.cerebras.example/v1"
    assert runtime["TICK_CHAIN"] == "on"
    assert runtime["TICK_ROUTER"] == "on"
    assert runtime["PLAYTEST_TELEMETRY"] == "1"


def test_session_meta_never_writes_secret_env_vars(
    isolated_logs: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    fake_key = "fake-cerebras-api-key-DO-NOT-LOG"
    fake_token = "fake-open-router-token-DO-NOT-LOG"
    fake_secret = "fake-xai-secret-DO-NOT-LOG"
    fake_playtest_key = "fake-playtest-api-key-DO-NOT-LOG"
    fake_tick_token = "fake-tick-solver-token-DO-NOT-LOG"
    monkeypatch.setenv("CEREBRAS_API_KEY", fake_key)
    monkeypatch.setenv("OPEN_ROUTER_TOKEN", fake_token)
    monkeypatch.setenv("XAI_SECRET", fake_secret)
    monkeypatch.setenv("PLAYTEST_API_KEY", fake_playtest_key)
    monkeypatch.setenv("TICK_SOLVER_TOKEN", fake_tick_token)
    monkeypatch.setenv("ANTHROPIC_PASSWORD", "fake-anthropic-password-DO-NOT-LOG")
    monkeypatch.setenv("CELERIS_CREDENTIAL", "fake-celeris-credential-DO-NOT-LOG")
    monkeypatch.setenv("OPENAI_AUTH", "fake-openai-auth-DO-NOT-LOG")
    monkeypatch.setenv("MERCURY_PRIVATE", "fake-mercury-private-DO-NOT-LOG")
    monkeypatch.setenv("CEREBRAS_MODEL", "safe-model")
    monkeypatch.setenv("CEREBRAS_API_URL", "https://user:s3cretpass@api.cerebras.example/v1")
    trajectory.reset_provenance_cache()

    client = TestClient(api_main.app)
    r = client.post("/sessions", json={"participant": "anon_sec", "cohort": "sec"})
    sid = r.json()["session_id"]
    headers = {"X-Member-Id": r.json()["member_id"]}
    assert client.post(f"/sessions/{sid}/start?use_mock=true", headers=headers).status_code == 200
    assert client.post(
        f"/sessions/{sid}/command?use_mock=true",
        json={"command": "look around"},
        headers=headers,
    ).status_code == 200

    raw = trajectory.trajectory_path(sid).read_text(encoding="utf-8")
    for leaked in (
        fake_key,
        fake_token,
        fake_secret,
        fake_playtest_key,
        fake_tick_token,
        "fake-anthropic-password-DO-NOT-LOG",
        "fake-celeris-credential-DO-NOT-LOG",
        "fake-openai-auth-DO-NOT-LOG",
        "fake-mercury-private-DO-NOT-LOG",
        "s3cretpass",
        "user:s3cretpass",
    ):
        assert leaked not in raw

    meta = next(rec for rec in _read_jsonl(trajectory.trajectory_path(sid)) if rec["type"] == "session_meta")
    runtime = meta["runtime_config"]
    for name in runtime:
        upper = name.upper()
        for marker in ("KEY", "SECRET", "TOKEN", "PASSWORD", "PASS", "CREDENTIAL", "AUTH", "PRIVATE"):
            assert marker not in upper
    assert runtime["CEREBRAS_MODEL"] == "safe-model"
    assert runtime["CEREBRAS_API_URL"] == "https://api.cerebras.example/v1"
    assert "CEREBRAS_API_KEY" not in runtime
    assert "OPEN_ROUTER_TOKEN" not in runtime
    assert "XAI_SECRET" not in runtime

    client.post(f"/sessions/{sid}/close", headers=headers)


def test_queued_input_on_queued_step_vs_command_turns(
    isolated_logs: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_CHAIN_MAX", "5")
    client = TestClient(api_main.app)

    r = client.post("/sessions", json={"participant": "anon_q", "cohort": "queue"})
    sid = r.json()["session_id"]
    headers = {"X-Member-Id": r.json()["member_id"]}
    assert client.post(f"/sessions/{sid}/start?use_mock=true", headers=headers).status_code == 200

    r_cmd = client.post(
        f"/sessions/{sid}/command?use_mock=true",
        json={"command": "inspect the door"},
        headers=headers,
    )
    assert r_cmd.status_code == 200

    queued = "walk to the chest and open it"
    api_main._sessions[sid]["chain_pending"] = queued
    r_chain = client.post(
        f"/sessions/{sid}/command?use_mock=true",
        json={"command": "ignored", "continue_chain": True},
        headers=headers,
    )
    assert r_chain.status_code == 200

    records = _read_jsonl(trajectory.trajectory_path(sid))
    turns = [rec for rec in records if rec["type"] == "turn"]
    assert len(turns) == 2

    command_turn = turns[0]
    assert command_turn["trigger"] == "command"
    assert command_turn["queued_input"] is None
    assert command_turn["commands"][0]["text"] == "inspect the door"

    queued_turn = turns[1]
    assert queued_turn["trigger"] == "queued step"
    assert queued_turn["commands"] == []
    assert queued_turn["queued_input"] == queued

    client.post(f"/sessions/{sid}/close", headers=headers)


def test_queued_input_multiplayer_queued_steps(
    isolated_logs: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "true")
    client = TestClient(api_main.app)

    r = client.post("/sessions", json={"participant": "anon_mpq", "cohort": "coop"})
    sid = r.json()["session_id"]
    host_mid = r.json()["member_id"]
    assert client.post(
        f"/sessions/{sid}/start?use_mock=true&starting_level=98_magic_template",
        headers={"X-Member-Id": host_mid},
    ).status_code == 200

    r_join = client.post(f"/sessions/{sid}/join", json={"name": "Guest"})
    assert r_join.status_code == 200

    entry = api_main._sessions[sid]
    members = entry["members"]
    steps = {
        members[0]["member_id"]: "walk north",
        members[1]["member_id"]: "walk east",
    }
    expected_input = mp.merged_command(members, {}, "", steps)
    entry["mp_steps"] = dict(steps)
    entry["chain_pending"] = expected_input
    entry["mp_pending"] = {}
    entry["mp_pending_ts"] = {}

    state = asyncio.run(api_main._mp_tick(sid, requester=None, use_mock=True))
    assert state is not None

    turns = [rec for rec in _read_jsonl(trajectory.trajectory_path(sid)) if rec["type"] == "turn"]
    assert len(turns) == 1
    turn = turns[0]
    assert turn["trigger"] == "queued step"
    assert turn["commands"] == []
    assert turn["queued_input"] == expected_input
    assert "walk north" in turn["queued_input"]
    assert "walk east" in turn["queued_input"]

    client.post(f"/sessions/{sid}/close", headers={"X-Member-Id": host_mid})


def test_screen_size_logged_once_and_old_clients_still_start(
    isolated_logs: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    client = TestClient(api_main.app)

    r = client.post("/sessions", json={"source": "lab"})
    assert r.status_code == 200
    sid = r.json()["session_id"]
    headers = {"X-Member-Id": r.json()["member_id"]}
    screen = {
        "viewport_width": 1366,
        "viewport_height": 650,
        "screen_width": 1920,
        "screen_height": 1080,
        "device_pixel_ratio": 1.25,
    }
    assert client.post(f"/sessions/{sid}/start?use_mock=true", json=screen, headers=headers).status_code == 200
    records = _read_jsonl(trajectory.trajectory_path(sid))
    meta = next(rec for rec in records if rec["type"] == "session_meta")
    assert meta["screen"] == screen
    assert [rec for rec in records if rec["type"] == "screen_size"] == []

    r_old = client.post("/sessions", json={})
    sid_old = r_old.json()["session_id"]
    headers_old = {"X-Member-Id": r_old.json()["member_id"]}
    assert client.post(f"/sessions/{sid_old}/start?use_mock=true", headers=headers_old).status_code == 200
    old_meta = next(rec for rec in _read_jsonl(trajectory.trajectory_path(sid_old)) if rec["type"] == "session_meta")
    assert "screen" not in old_meta

    r_bad = client.post("/sessions", json={})
    sid_bad = r_bad.json()["session_id"]
    headers_bad = {"X-Member-Id": r_bad.json()["member_id"]}
    bad = {
        "viewport_width": 999999,
        "viewport_height": 650,
        "screen_width": 1920,
        "screen_height": 1080,
        "device_pixel_ratio": 1.0,
    }
    assert client.post(f"/sessions/{sid_bad}/start?use_mock=true", json=bad, headers=headers_bad).status_code == 200
    bad_meta = next(rec for rec in _read_jsonl(trajectory.trajectory_path(sid_bad)) if rec["type"] == "session_meta")
    assert "screen" not in bad_meta


def test_parse_screen_metrics_bounds():
    ok = trajectory.parse_screen_metrics(
        {
            "viewport_width": 1280,
            "viewport_height": 720,
            "screen_width": 1280,
            "screen_height": 720,
            "device_pixel_ratio": 2,
        }
    )
    assert ok["viewport_width"] == 1280 and ok["device_pixel_ratio"] == 2.0
    assert trajectory.parse_screen_metrics({"viewport_width": 1280}) is None
    assert trajectory.parse_screen_metrics(
        {
            "viewport_width": 0,
            "viewport_height": 720,
            "screen_width": 1280,
            "screen_height": 720,
            "device_pixel_ratio": 1,
        }
    ) is None
    assert trajectory.parse_screen_metrics(
        {
            "viewport_width": 1280,
            "viewport_height": 720,
            "screen_width": 1280,
            "screen_height": 720,
            "device_pixel_ratio": 99,
        }
    ) is None


def test_session_meta_gated_off(isolated_logs: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PLAYTEST_TELEMETRY", raising=False)
    trajectory.log_session_meta("sess-off")
    assert not trajectory.trajectory_path("sess-off").exists()
    assert trajectory.collect_runtime_config({"CEREBRAS_API_KEY": "x", "CEREBRAS_MODEL": "m"}) == {
        "CEREBRAS_MODEL": "m"
    }
