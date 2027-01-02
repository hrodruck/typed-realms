"""Server patch notes and the per-player debug data returned with each turn."""

from __future__ import annotations

import json

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.api.patch_notes import load_patch_notes
from core.engine.tick_chain import TickRouter
from core.main import app
from tests.test_arrival import LEAVE_EAST, _ArrivalEcho, _Scripted, _turn


def test_patch_notes_load_and_fall_back(tmp_path):
    shipped = load_patch_notes()
    assert shipped["client_version"] and len(shipped["entries"]) >= 2
    assert all(e["version"] and e["date"] and e["items"] for e in shipped["entries"])
    assert load_patch_notes(tmp_path / "missing.json") == {"client_version": "", "entries": []}
    bad = tmp_path / "bad.json"
    bad.write_text("[1, 2]", encoding="utf-8")
    assert load_patch_notes(bad) == {"client_version": "", "entries": []}
    ok = tmp_path / "ok.json"
    ok.write_text(json.dumps({"client_version": "9.9", "entries": [{"version": "9.9"}]}), encoding="utf-8")
    assert load_patch_notes(ok)["client_version"] == "9.9"


def test_shipped_patch_notes_content():
    data = load_patch_notes()
    entries = data["entries"]
    assert data["client_version"] and entries[0]["version"] == data["client_version"]
    keys = [(e["date"], tuple(int(p) for p in e["version"].split("."))) for e in entries]
    assert keys == sorted(keys, reverse=True), "newest first"
    blob = "\n".join(item.lower() for e in entries for item in e["items"])
    for needle in ("instead of an arch", "discord", "start screen", "4000", "command history"):
        assert needle in blob, needle
    assert "2000" not in blob
    assert "debug panel" in blob and "server" in blob  # this change's own note


@pytest.mark.asyncio
async def test_patch_notes_endpoint():
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        r = await client.get("/patch-notes")
    assert r.status_code == 200
    assert r.json() == load_patch_notes()


async def _play_one_turn(monkeypatch, command: str):
    monkeypatch.setenv("TICK_CHAIN", "on")
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    leave = _turn("You step through.", "{}", LEAVE_EAST.replace("one_tool_east", "treasure_dungeon_level_2"))
    router = _Scripted([leave], "r-model")
    monkeypatch.setattr(main_module, "_get_tick_router", lambda: TickRouter(router, _Scripted([], "s")))
    arrival = _ArrivalEcho("You arrive in the atrium.", "arrival-model", lambda: list(main_module._sessions.values())[-1]["orchestrator"].session)
    monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions")).json()["session_id"]
        await client.post(f"/sessions/{sid}/start?use_mock=true")
        main_module._sessions[sid]["orchestrator"].llm_client = None
        return sid, (await client.post(f"/sessions/{sid}/command", json={"command": command})).json()


@pytest.mark.asyncio
async def test_turn_returns_only_its_own_model_calls(monkeypatch):
    monkeypatch.delenv("PLAYER_DEBUG", raising=False)
    sid, state = await _play_one_turn(monkeypatch, "go east")
    calls = state["debug"]
    assert [c["kind"] for c in calls] == ["tick", "arrival"]
    assert calls[0]["command"].startswith("go east") and calls[0]["model"] == "r-model"
    assert "go east" in calls[0]["prompt"] and "You step through." in calls[0]["response"]
    assert calls[1]["model"] == "arrival-model" and "atrium" in calls[1]["response"]
    # Taken once: the session's buffer is empty, and another session never sees these calls.
    assert main_module._sessions[sid]["orchestrator"].debug_calls == []
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        other = (await client.post("/sessions")).json()["session_id"]
        started = (await client.post(f"/sessions/{other}/start?use_mock=true")).json()
    assert started["debug"] == []


@pytest.mark.asyncio
async def test_player_debug_off_sends_nothing(monkeypatch):
    monkeypatch.setenv("PLAYER_DEBUG", "off")
    _sid, state = await _play_one_turn(monkeypatch, "go east")
    assert state["debug"] == []
