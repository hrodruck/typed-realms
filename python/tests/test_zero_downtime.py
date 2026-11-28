"""Sessions survive a server restart, turns are not replayed on retry, and deploy probes work."""

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.api.session_store import SessionStore
from core.main import app


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = SessionStore(tmp_path / "sessions")
    monkeypatch.setattr(main_module, "_session_store", s)
    return s


def _client() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def _simulate_restart() -> None:
    main_module._sessions.clear()
    main_module._turn_locks.clear()


async def test_run_resumes_after_restart(store):
    async with _client() as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        r = await client.post(f"/sessions/{sid}/command?use_mock=true", json={"command": "look around"})
        before = r.json()

        _simulate_restart()

        r = await client.get(f"/sessions/{sid}/state")
        assert r.status_code == 200
        after = r.json()
        assert after["turn_number"] == before["turn_number"]
        assert after["level_name"] == before["level_name"]
        assert after["grid"] == before["grid"]

        r = await client.post(f"/sessions/{sid}/command?use_mock=true", json={"command": "wait"})
        assert r.json()["turn_number"] == before["turn_number"] + 1


async def test_retried_command_is_not_played_twice(store):
    async with _client() as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        body = {"command": "look around", "request_id": "turn-abc"}
        first = (await client.post(f"/sessions/{sid}/command?use_mock=true", json=body)).json()
        _simulate_restart()  # the retry may land on the new instance
        again = (await client.post(f"/sessions/{sid}/command?use_mock=true", json=body)).json()
        assert again["turn_number"] == first["turn_number"]
        state = (await client.get(f"/sessions/{sid}/state")).json()
        assert state["turn_number"] == first["turn_number"]


async def test_closed_session_is_gone(store):
    async with _client() as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        assert (await client.post(f"/sessions/{sid}/close")).json() == {"closed": True}
        assert store.load(sid) is None
        assert (await client.get(f"/sessions/{sid}/state")).status_code == 404


async def test_unknown_or_unsafe_session_id_is_404(store):
    async with _client() as client:
        assert (await client.get("/sessions/not-a-session/state")).status_code == 404
        assert (await client.get("/sessions/..%2F..%2Fetc/state")).status_code == 404


async def test_healthz_and_version_headers(store, monkeypatch):
    async with _client() as client:
        r = await client.get("/healthz")
        assert r.status_code == 200
        assert r.json()["protocol_version"] == main_module.PROTOCOL_VERSION
        r = await client.post("/sessions")
        assert r.headers["X-Protocol-Version"] == str(main_module.PROTOCOL_VERSION)

        # A client older than the oldest supported protocol is told to reload.
        monkeypatch.setattr(main_module, "MIN_CLIENT_PROTOCOL", 2)
        r = await client.post("/sessions", headers={"X-Client-Protocol": "1"})
        assert r.status_code == 426
        assert (await client.post("/sessions", headers={"X-Client-Protocol": "2"})).status_code == 200


async def test_draining_refuses_new_turns_but_serves_reads(store, monkeypatch):
    async with _client() as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        monkeypatch.setattr(main_module, "_draining", True)
        r = await client.post(f"/sessions/{sid}/command?use_mock=true", json={"command": "look"})
        assert r.status_code == 503
        assert r.headers.get("Retry-After")
        assert (await client.get(f"/sessions/{sid}/state")).status_code == 200
        assert (await client.get("/healthz")).status_code == 503


async def test_expired_session_file_is_removed(store, monkeypatch):
    async with _client() as client:
        sid = (await client.post("/sessions")).json()["session_id"]
    assert store.load(sid) is not None
    monkeypatch.setenv("SESSION_TTL_SECONDS", "-1")
    await main_module._cleanup_inactive_sessions_once()
    assert store.load(sid) is None
