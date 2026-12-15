"""Server-side hotkey slots: per seat, per session."""
import json
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.api import hotkeys as hk
from core.api import multiplayer as mp
from core.main import app

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"


@pytest.fixture(autouse=True)
def _no_real_models(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.setattr(mp, "MERGE_WINDOW_SEC", 30.0)


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _started(client, level="chant_prototype"):
    created = (await client.post("/sessions")).json()
    sid = created["session_id"]
    host = {"X-Member-Id": created["member_id"]}
    r = await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level={level}", headers=host)
    assert r.status_code == 200, r.text
    return sid, host, r.json()


def test_defaults_and_realm_override():
    assert hk.DEFAULT_SLOTS[:2] == ["", ""] and hk.DEFAULT_SLOTS[2] == "Attack the nearest creature"
    assert hk.DEFAULT_SLOTS[5] == "Look around" and hk.DEFAULT_SLOTS[6:] == ["", "", ""]
    assert hk.realm_slots({"Hotkeys": ["Sing"]}) == ["Sing"] + [""] * 8
    assert hk.realm_slots({}) == hk.DEFAULT_SLOTS


def test_chant_rooms_have_no_starter_chants():
    for name in ["chant_prototype", "chant_medusa", "chant_west", "chant_east", "chant_exit"]:
        level = json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))
        assert "StarterChants" not in level
        assert "memorized spells" not in level["Behaviors"]["ClassPick"]


@pytest.mark.asyncio
async def test_slots_are_sent_edited_reset_and_reset_by_a_new_run():
    async with _client() as client:
        sid, host, state = await _started(client)
        assert state["hotkeys"] == hk.DEFAULT_SLOTS
        r = await client.post(f"/sessions/{sid}/hotkeys", json={"slots": ["a", "b"]}, headers=host)
        assert r.status_code == 200 and r.json()["hotkeys"] == ["a", "b"] + [""] * 7
        assert (await client.get(f"/sessions/{sid}/state", headers=host)).json()["hotkeys"][0] == "a"
        r = await client.post(f"/sessions/{sid}/hotkeys", json={"reset": True}, headers=host)
        assert r.json()["hotkeys"] == hk.DEFAULT_SLOTS
        await client.post(f"/sessions/{sid}/hotkeys", json={"slots": ["x"]}, headers=host)
        r = await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level=chant_prototype", headers=host)
        assert r.json()["hotkeys"] == hk.DEFAULT_SLOTS
        assert (await client.post(f"/sessions/{sid}/hotkeys", json={"slots": []},
                                  headers={"X-Member-Id": "nobody"})).status_code == 403


@pytest.mark.asyncio
async def test_each_seat_has_its_own_slots_and_a_reclaimed_seat_keeps_them():
    async with _client() as client:
        sid, host, _ = await _started(client, level="01_treasure_dungeon")
        r = await client.post(f"/sessions/{sid}/join", json={"name": "Bo"})
        out = r.json()
        guest = {"X-Member-Id": out["member_id"]}
        assert out["state"]["hotkeys"] == hk.DEFAULT_SLOTS
        await client.post(f"/sessions/{sid}/hotkeys", json={"slots": ["Bo's"]}, headers=guest)
        assert (await client.get(f"/sessions/{sid}/state", headers=host)).json()["hotkeys"] == hk.DEFAULT_SLOTS
        r = await client.post(f"/sessions/{sid}/join", json={"name": "Bo", "member_id": out["member_id"]})
        assert r.json()["rejoined"] and r.json()["state"]["hotkeys"][0] == "Bo's"
