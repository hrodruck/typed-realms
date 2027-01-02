"""Tests for the read-only playtest logs HTTP API."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import core.main as api_main
from core.logging import llm_interactions, model_errors, playtest_logs, trajectory


TOKEN = "playtest-logs-secret-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _write_jsonl(path: Path, records: list[dict], extra: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(rec, ensure_ascii=False) for rec in records]
    path.write_text("\n".join(lines) + ("\n" if lines else "") + extra, encoding="utf-8")


def _meta(session_id: str, **overrides) -> dict:
    rec = {
        "type": "session_meta",
        "ts": _iso(datetime.now(timezone.utc) - timedelta(minutes=10)),
        "session_id": session_id,
        "participant": "p01",
        "cohort": "c1",
        "source": "lab",
        "consent": True,
        "brief": "v2",
        "git_commit": "abc123",
        "git_branch": "develop",
        "level_hashes": {"00_one_tool": "deadbeef"},
        "runtime_config": {"LLM_PROVIDER": "cerebras"},
    }
    rec.update(overrides)
    return rec


def _turn(session_id: str, turn: int, **overrides) -> dict:
    rec = {
        "type": "turn",
        "ts": _iso(datetime.now(timezone.utc) - timedelta(minutes=9)),
        "session_id": session_id,
        "participant": "p01",
        "cohort": "c1",
        "source": "lab",
        "consent": True,
        "brief": "v2",
        "turn": turn,
        "level": "00_one_tool",
        "trigger": "command",
        "window_ms": 8000,
        "reaction_ms": 400,
        "timed_out": False,
        "commands": [{"member": "Player", "text": "look", "reaction_ms": 400}],
        "queued_input": None,
        "state_before_sha": "a" * 64,
        "state_after_sha": "b" * 64,
        "reasoning": "think",
        "player_view": "You look. [b]Door[/b]",
        "object_updates": {"Door": "open"},
        "grid_delta": {"0,0": "Floor"},
        "has_ended": False,
        "has_won": False,
        "has_lost": False,
        "companion": None,
    }
    rec.update(overrides)
    return rec


@pytest.fixture
def logs_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "llm_logs"
    playtest_logs.set_logs_root_override(root)
    monkeypatch.setattr(llm_interactions, "get_llm_logs_dir", lambda: root)
    monkeypatch.setattr(trajectory, "get_session_log_dir", lambda sid: root / (sid or "unknown"))
    monkeypatch.setenv("PLAYTEST_LOGS_TOKEN", TOKEN)
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.delenv("GAME_CLIENT_TOKEN", raising=False)
    yield root
    playtest_logs.set_logs_root_override(None)
    playtest_logs.clear_summary_cache()
    model_errors.reset_error_throttle()


@pytest.fixture
def client() -> TestClient:
    return TestClient(api_main.app)


def test_disabled_when_token_unset(logs_dir: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("PLAYTEST_LOGS_TOKEN", raising=False)
    r = client.get("/playtest-logs/sessions", headers=AUTH)
    assert r.status_code == 404
    assert r.json()["detail"]
    r2 = client.get("/playtest-logs/sessions/abc/events", headers=AUTH)
    assert r2.status_code == 404


def test_disabled_when_token_empty(logs_dir: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLAYTEST_LOGS_TOKEN", "   ")
    r = client.get("/playtest-logs/sessions", headers=AUTH)
    assert r.status_code == 404


def test_auth_required_and_game_client_token_rejected(
    logs_dir: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    sid = "11111111-1111-1111-1111-111111111111"
    _write_jsonl(logs_dir / sid / "trajectory.jsonl", [_meta(sid), _turn(sid, 1)])

    assert client.get("/playtest-logs/sessions").status_code == 401
    assert client.get("/playtest-logs/sessions", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get(
        "/playtest-logs/sessions",
        headers={"Authorization": f"Bearer {TOKEN}x"},
    ).status_code == 401

    monkeypatch.setattr(api_main, "GAME_CLIENT_TOKEN", "client-token-baked-in")
    assert client.get(
        "/playtest-logs/sessions",
        headers={"Authorization": "Bearer client-token-baked-in"},
    ).status_code == 401
    assert client.get(
        "/playtest-logs/sessions",
        headers={"X-Game-Token": "client-token-baked-in"},
    ).status_code == 401

    ok = client.get("/playtest-logs/sessions", headers=AUTH)
    assert ok.status_code == 200
    body = ok.json()
    assert "now" in body
    assert len(body["sessions"]) == 1
    assert body["sessions"][0]["session_id"] == sid


def test_list_filters_hours_cohort_and_untagged(logs_dir: Path, client: TestClient):
    now = datetime.now(timezone.utc)
    tagged = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
    other = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
    untagged = "cccccccc-cccc-cccc-cccc-cccccccccccc"
    old = "dddddddd-dddd-dddd-dddd-dddddddddddd"

    _write_jsonl(
        logs_dir / tagged / "trajectory.jsonl",
        [_meta(tagged, ts=_iso(now - timedelta(hours=1)), cohort="alpha"), _turn(tagged, 1, ts=_iso(now - timedelta(minutes=5)), cohort="alpha")],
    )
    _write_jsonl(
        logs_dir / other / "trajectory.jsonl",
        [_meta(other, ts=_iso(now - timedelta(hours=2)), cohort="beta", participant="p02")],
    )
    _write_jsonl(
        logs_dir / untagged / "trajectory.jsonl",
        [_meta(untagged, participant="", cohort="", ts=_iso(now - timedelta(minutes=3)))],
    )
    old_path = logs_dir / old / "trajectory.jsonl"
    _write_jsonl(old_path, [_meta(old, ts=_iso(now - timedelta(hours=48)), cohort="alpha")])
    old_mtime = time.time() - 48 * 3600
    os.utime(old_path, (old_mtime, old_mtime))

    default = client.get("/playtest-logs/sessions", headers=AUTH).json()["sessions"]
    ids = [row["session_id"] for row in default]
    assert tagged in ids
    assert other in ids
    assert untagged not in ids
    assert old not in ids
    assert ids[0] == tagged

    tagged_only = client.get("/playtest-logs/sessions?include_untagged=true", headers=AUTH).json()["sessions"]
    assert untagged in [row["session_id"] for row in tagged_only]

    cohort = client.get("/playtest-logs/sessions?cohort=alpha", headers=AUTH).json()["sessions"]
    assert [row["session_id"] for row in cohort] == [tagged]

    limited = client.get("/playtest-logs/sessions?limit=1", headers=AUTH).json()["sessions"]
    assert len(limited) == 1
    assert limited[0]["session_id"] == tagged

    row = next(item for item in default if item["session_id"] == tagged)
    for key in (
        "session_id", "participant", "cohort", "source", "brief", "consent",
        "started_at", "last_activity_at", "last_command_at", "start_level",
        "current_level", "turns", "commands", "has_ended", "has_won", "has_lost",
        "left", "git_commit", "screen",
    ):
        assert key in row
    assert row["participant"] == "p01"
    assert row["cohort"] == "alpha"
    assert row["source"] == "lab"
    assert row["brief"] == "v2"
    assert row["turns"] == 1
    assert row["commands"] == 1
    assert row["start_level"] == "00_one_tool"
    assert row["current_level"] == "00_one_tool"
    assert row["git_commit"] == "abc123"
    assert row["consent"] is True
    assert row["left"] is False
    assert row["has_ended"] is False
    assert row["screen"] is None
    assert row["last_command_at"]
    assert isinstance(row["turns"], int)
    assert isinstance(row["commands"], int)


def test_events_omit_fields_presence_and_support_cursor(logs_dir: Path, client: TestClient):
    sid = "eeeeeeee-eeee-eeee-eeee-eeeeeeeeeeee"
    path = logs_dir / sid / "trajectory.jsonl"
    records = [
        _meta(sid),
        {"type": "lifecycle", "event": "presence", "ts": _iso(datetime.now(timezone.utc)), "session_id": sid, "turn": 0},
        _turn(sid, 1, latency_ms=123.4),
        {"type": "lifecycle", "event": "leave", "ts": _iso(datetime.now(timezone.utc)), "session_id": sid, "turn": 1},
        _turn(sid, 2, trigger="timer", commands=[], timed_out=True),
    ]
    _write_jsonl(path, records)

    first = client.get(f"/playtest-logs/sessions/{sid}/events?limit=2", headers=AUTH)
    assert first.status_code == 200
    page = first.json()
    assert page["session_id"] == sid
    assert page["has_more"] is True
    assert len(page["records"]) == 2
    meta = page["records"][0]
    assert meta["type"] == "session_meta"
    assert "level_hashes" not in meta
    turn = page["records"][1]
    assert turn["type"] == "turn"
    assert turn["latency_ms"] == 123.4
    for omitted in ("object_updates", "grid_delta", "state_before_sha", "state_after_sha"):
        assert omitted not in turn
    assert all(rec.get("event") != "presence" for rec in page["records"])

    second = client.get(
        f"/playtest-logs/sessions/{sid}/events?limit=10&cursor={page['cursor']}",
        headers=AUTH,
    )
    assert second.status_code == 200
    rest = second.json()
    assert rest["has_more"] is False
    types_events = [(rec["type"], rec.get("event"), rec.get("turn")) for rec in rest["records"]]
    assert ("lifecycle", "leave", 1) in types_events
    assert any(rec["type"] == "turn" and rec["turn"] == 2 for rec in rest["records"])
    assert rest["records"][-1]["latency_ms"] is None

    again = client.get(
        f"/playtest-logs/sessions/{sid}/events?cursor={rest['cursor']}",
        headers=AUTH,
    ).json()
    assert again["records"] == []
    assert again["has_more"] is False

    listed = client.get("/playtest-logs/sessions", headers=AUTH).json()["sessions"]
    row = next(item for item in listed if item["session_id"] == sid)
    assert row["left"] is True
    assert row["turns"] == 2
    assert row["commands"] == 1


def test_partial_last_line_and_malformed_lines(logs_dir: Path, client: TestClient):
    sid = "ffffffff-ffff-ffff-ffff-ffffffffffff"
    path = logs_dir / sid / "trajectory.jsonl"
    complete = json.dumps(_meta(sid)) + "\n" + "{not-json\n" + json.dumps(_turn(sid, 1)) + "\n"
    partial = '{"type":"turn","turn":2'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(complete + partial, encoding="utf-8")

    page = client.get(f"/playtest-logs/sessions/{sid}/events", headers=AUTH).json()
    assert [rec["type"] for rec in page["records"]] == ["session_meta", "turn"]
    assert page["records"][1]["turn"] == 1
    cursor = page["cursor"]

    # Completing the partial line makes the new turn visible on the next poll.
    with path.open("a", encoding="utf-8") as fh:
        fh.write(',"ts":"%s","session_id":"%s","level":"00_one_tool","trigger":"command","commands":[{"text":"go"}]}\n' % (
            _iso(datetime.now(timezone.utc)),
            sid,
        ))
    nxt = client.get(f"/playtest-logs/sessions/{sid}/events?cursor={cursor}", headers=AUTH).json()
    assert len(nxt["records"]) == 1
    assert nxt["records"][0]["turn"] == 2


def test_path_traversal_rejected(logs_dir: Path, client: TestClient, tmp_path: Path):
    secret = tmp_path / "secret.jsonl"
    secret.write_text(json.dumps(_meta("secret")) + "\n", encoding="utf-8")
    logs_dir.mkdir(parents=True, exist_ok=True)

    for bad in (
        "../secret",
        "..",
        ".",
        "foo/../../secret",
        "foo\\bar",
        "%2e%2e",
    ):
        r = client.get(f"/playtest-logs/sessions/{bad}/events", headers=AUTH)
        assert r.status_code == 404, bad

    escaped = client.get("/playtest-logs/sessions/..%2Fsecret/events", headers=AUTH)
    assert escaped.status_code == 404


def test_unknown_session_404(logs_dir: Path, client: TestClient):
    logs_dir.mkdir(parents=True, exist_ok=True)
    r = client.get("/playtest-logs/sessions/no-such-session/events", headers=AUTH)
    assert r.status_code == 404
    assert r.json()["detail"]


def test_read_does_not_create_logs_dir(tmp_path: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch):
    missing = tmp_path / "does-not-exist" / "llm_logs"
    playtest_logs.set_logs_root_override(missing)
    monkeypatch.setenv("PLAYTEST_LOGS_TOKEN", TOKEN)
    try:
        r = client.get("/playtest-logs/sessions", headers=AUTH)
        assert r.status_code == 200
        assert r.json()["sessions"] == []
        assert not missing.exists()
        r2 = client.get("/playtest-logs/sessions/aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa/events", headers=AUTH)
        assert r2.status_code == 404
        assert not missing.exists()
    finally:
        playtest_logs.set_logs_root_override(None)


def test_persistent_world_session_id(logs_dir: Path, client: TestClient):
    sid = "pw-oakhaven-10_oakhaven_square"
    _write_jsonl(
        logs_dir / sid / "trajectory.jsonl",
        [_meta(sid, participant="pw1", cohort="world"), _turn(sid, 1, level="10_oakhaven_square")],
    )
    listed = client.get("/playtest-logs/sessions", headers=AUTH).json()["sessions"]
    assert any(row["session_id"] == sid for row in listed)
    events = client.get(f"/playtest-logs/sessions/{sid}/events", headers=AUTH)
    assert events.status_code == 200
    assert events.json()["records"][1]["level"] == "10_oakhaven_square"


def test_token_never_written_to_runtime_config(
    logs_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    monkeypatch.setenv("PLAYTEST_LOGS_TOKEN", TOKEN)
    trajectory.reset_provenance_cache()
    trajectory.log_session_meta("sess-token", entry={"playtest_tags": {"participant": "p", "cohort": "c"}})
    raw = (logs_dir / "sess-token" / "trajectory.jsonl").read_text(encoding="utf-8")
    assert TOKEN not in raw
    meta = json.loads(raw.splitlines()[0])
    runtime = meta["runtime_config"]
    assert "PLAYTEST_LOGS_TOKEN" not in runtime
    for name in runtime:
        assert "TOKEN" not in name.upper()
    trajectory.reset_provenance_cache()


def test_live_session_records_latency_ms(
    logs_dir: Path, client: TestClient, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    created = client.post("/sessions", json={"participant": "live1", "cohort": "live"})
    assert created.status_code == 200
    sid = created.json()["session_id"]
    headers = {"X-Member-Id": created.json()["member_id"]}
    assert client.post(f"/sessions/{sid}/start?use_mock=true", headers=headers).status_code == 200
    assert client.post(
        f"/sessions/{sid}/command?use_mock=true",
        json={"command": "look around"},
        headers=headers,
    ).status_code == 200

    events = client.get(f"/playtest-logs/sessions/{sid}/events", headers=AUTH)
    assert events.status_code == 200
    turns = [rec for rec in events.json()["records"] if rec["type"] == "turn"]
    assert turns
    assert isinstance(turns[0]["latency_ms"], (int, float))
    listed = client.get("/playtest-logs/sessions", headers=AUTH).json()["sessions"]
    assert any(row["session_id"] == sid and row["participant"] == "live1" for row in listed)
    client.post(f"/sessions/{sid}/close", headers=headers)


def test_invalid_cursor_400(logs_dir: Path, client: TestClient):
    sid = "99999999-9999-9999-9999-999999999999"
    _write_jsonl(logs_dir / sid / "trajectory.jsonl", [_meta(sid)])
    r = client.get(f"/playtest-logs/sessions/{sid}/events?cursor=not-a-cursor", headers=AUTH)
    assert r.status_code == 400


_OK_TURN = """
<response>
### Player View
You look around the room.

### Optional Object Updates
{}

### Grid Delta
{}

### Ending Status
{
  "HasEnded": false,
  "HasWon": false,
  "HasLost": false,
  "NewLevel": "",
  "PersistencyKeys": [],
  "MessageToNewLevel": ""
}
</response>
"""


class _FailingClient:
    def __init__(self, error: Exception):
        self.error = error
        self.default_model = "fail-model"
        self.calls = 0

    async def generate(self, prompt: str, model=None) -> str:
        self.calls += 1
        raise self.error

    async def close(self):
        pass


class _OkClient:
    default_model = "ok-model"

    async def generate(self, prompt: str, model=None) -> str:
        return _OK_TURN

    async def close(self):
        pass


def _http_error(status: int, reason: str) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://example.invalid/chat/completions")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(reason, request=request, response=response)


def _start_tagged(client: TestClient) -> tuple[str, dict]:
    created = client.post("/sessions", json={"participant": "p402", "cohort": "outage"})
    assert created.status_code == 200
    sid = created.json()["session_id"]
    headers = {"X-Member-Id": created.json()["member_id"]}
    assert client.post(f"/sessions/{sid}/start?use_mock=true", headers=headers).status_code == 200
    return sid, headers


def test_command_402_is_visible_in_playtest_logs(
    logs_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    client = TestClient(api_main.app, raise_server_exceptions=False)
    sid, headers = _start_tagged(client)
    api_main._sessions[sid]["orchestrator"].llm_client = _FailingClient(
        _http_error(402, "Payment Required")
    )

    failed = client.post(
        f"/sessions/{sid}/command?use_mock=false",
        json={"command": "look around"},
        headers=headers,
    )
    assert failed.status_code == 500

    events = client.get(f"/playtest-logs/sessions/{sid}/events", headers=AUTH)
    assert events.status_code == 200
    errors = [rec for rec in events.json()["records"] if rec["type"] == "model_error"]
    assert errors
    err = errors[-1]
    assert err["status"] == 402
    assert err["kind"] == "payment_required"
    assert "402" in err["message"]
    assert err["commands"]
    listed = client.get("/playtest-logs/sessions", headers=AUTH).json()["sessions"]
    row = next(item for item in listed if item["session_id"] == sid)
    assert row["errors"] >= 1
    assert row["failing"] is True
    assert row["last_error"]["kind"] == "payment_required"
    assert row["last_error_at"]
    assert row["last_attempt_at"]
    raw = ""
    err_path = logs_dir / sid / "model_errors.jsonl"
    if err_path.exists():
        raw = err_path.read_text(encoding="utf-8")
    assert "Bearer" not in raw
    assert "PLAYTEST_LOGS_TOKEN" not in raw


def test_command_timeout_is_visible(logs_dir: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    client = TestClient(api_main.app, raise_server_exceptions=False)
    sid, headers = _start_tagged(client)
    api_main._sessions[sid]["orchestrator"].llm_client = _FailingClient(
        httpx.ReadTimeout("timed out")
    )
    failed = client.post(
        f"/sessions/{sid}/command?use_mock=false",
        json={"command": "open the door"},
        headers=headers,
    )
    assert failed.status_code == 500
    events = client.get(f"/playtest-logs/sessions/{sid}/events", headers=AUTH).json()["records"]
    err = next(rec for rec in events if rec["type"] == "model_error")
    assert err["kind"] == "timeout"
    assert err["status"] is None
    row = next(
        item
        for item in client.get("/playtest-logs/sessions", headers=AUTH).json()["sessions"]
        if item["session_id"] == sid
    )
    assert row["failing"] is True
    assert row["last_error"]["kind"] == "timeout"


def test_recovery_after_model_error(logs_dir: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    client = TestClient(api_main.app, raise_server_exceptions=False)
    sid, headers = _start_tagged(client)
    api_main._sessions[sid]["orchestrator"].llm_client = _FailingClient(
        _http_error(402, "Payment Required")
    )
    assert client.post(
        f"/sessions/{sid}/command?use_mock=false",
        json={"command": "look around"},
        headers=headers,
    ).status_code == 500

    api_main._sessions[sid]["orchestrator"].llm_client = _OkClient()
    ok = client.post(
        f"/sessions/{sid}/command?use_mock=false",
        json={"command": "look around"},
        headers=headers,
    )
    assert ok.status_code == 200
    row = next(
        item
        for item in client.get("/playtest-logs/sessions", headers=AUTH).json()["sessions"]
        if item["session_id"] == sid
    )
    assert row["failing"] is False
    assert row["turns"] >= 1
    assert row["errors"] >= 1
    events = client.get(f"/playtest-logs/sessions/{sid}/events", headers=AUTH).json()["records"]
    assert any(rec["type"] == "model_error" for rec in events)
    assert any(rec["type"] == "turn" for rec in events)


def test_first_turn_failure_lists_tagged_session(
    logs_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PLAYTEST_TELEMETRY", "1")
    from core.engine import orchestrator

    monkeypatch.setattr(orchestrator, "ARRIVAL_RETRY_BACKOFF_SECONDS", 0)
    monkeypatch.setattr(orchestrator, "ARRIVAL_RETRY_JITTER_SECONDS", 0)
    client = TestClient(api_main.app, raise_server_exceptions=False)
    created = client.post("/sessions", json={"participant": "first", "cohort": "boot"})
    sid = created.json()["session_id"]
    headers = {"X-Member-Id": created.json()["member_id"]}
    api_main._sessions[sid]["orchestrator"].llm_client = _FailingClient(
        _http_error(402, "Payment Required")
    )
    started = client.post(f"/sessions/{sid}/start?use_mock=false", headers=headers)
    # Arrival start falls back to the opening text; the failed model call must still be logged.
    assert started.status_code in (200, 500)

    listed = client.get("/playtest-logs/sessions", headers=AUTH).json()["sessions"]
    row = next(item for item in listed if item["session_id"] == sid)
    assert row["participant"] == "first"
    assert row["cohort"] == "boot"
    assert row["turns"] == 0
    assert row["errors"] >= 1
    assert row["failing"] is True
    assert row["current_level"]
    events = client.get(f"/playtest-logs/sessions/{sid}/events", headers=AUTH).json()["records"]
    assert any(rec["type"] == "model_error" for rec in events)
    if started.status_code == 200:
        client.post(f"/sessions/{sid}/close", headers=headers)
