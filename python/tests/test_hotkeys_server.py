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


async def _started(client, level="98_magic_template"):
    created = (await client.post("/sessions")).json()
    sid = created["session_id"]
    host = {"X-Member-Id": created["member_id"]}
    r = await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level={level}", headers=host)
    assert r.status_code == 200, r.text
    return sid, host, r.json()


def test_defaults_and_realm_override():
    assert hk.DEFAULT_SLOTS[0] == "Attack the nearest creature"
    assert hk.DEFAULT_SLOTS[3] == "Look around" and hk.DEFAULT_SLOTS[4:] == [""] * 5
    assert hk.realm_slots({"Hotkeys": ["Sing"]}) == ["Sing"] + [""] * 8
    assert hk.realm_slots({}) == hk.DEFAULT_SLOTS
    one_tool = json.loads((LEVELS_DIR / "00_one_tool.json").read_text(encoding="utf-8"))
    oak = json.loads((LEVELS_DIR / "10_oakhaven_square.json").read_text(encoding="utf-8"))
    expected = [
        "Attack the nearest creature",
        "Dodge away from the nearest threat",
        "Hide in the nearest cover",
        "Look around",
    ] + [""] * 5
    assert hk.realm_slots(one_tool) == expected
    assert hk.realm_slots(oak) == expected
    assert hk.defaults_for({}, one_tool) == expected
    assert hk.defaults_for({"hotkey_defaults": expected}, {}) == expected
    for name in (
        "00_one_tool", "one_tool_medusa", "one_tool_east", "one_tool_west", "one_tool_exit",
        "10_oakhaven_square", "oakhaven_market", "oakhaven_tavern", "oakhaven_gate",
        "oakhaven_whereabouts", "oakhaven_forest_hollow", "oakhaven_forest_wolves",
        "oakhaven_forest_camp", "oakhaven_forest_ruins", "oakhaven_forest_ambush",
        "99_level_template",
    ):
        data = json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))
        assert data["Hotkeys"] == expected[:4], name
    editor = json.loads((LEVELS_DIR.parents[1] / "thin_godot" / "data" / "level_template.json").read_text(encoding="utf-8"))
    assert editor["Hotkeys"] == expected[:4]


def _magic():
    return json.loads((LEVELS_DIR / "98_magic_template.json").read_text(encoding="utf-8"))


def test_magic_template_offers_three_classes_with_one_starter_chant_each():
    level = _magic()
    pick = level["Behaviors"]["ClassPick"]
    assert "offers them these three" in pick and "memorized spells" not in pick
    for gone in ("Kin mage", "Beastspeaker", "Wordwright"):
        assert gone not in pick
    starters = level["StarterChants"]
    assert sorted(starters) == ["Artificer", "Daynight mage", "Elementalist"]
    assert [c["name"] for c in starters["Elementalist"]] == ["Gust Slam"]
    assert [c["name"] for c in starters["Artificer"]] == ["Keen Edge"]
    assert [c["name"] for c in starters["Daynight mage"]] == ["Drowsy Hour"]


def _starter(cls):
    return _magic()["StarterChants"][cls][0]["text"]


def test_starter_chant_helpers_match_class_spellings():
    level = _magic()
    assert hk.starter_chants(level, "none") == []
    assert hk.starter_chants(level, "Elementalist") == [_starter("Elementalist")]
    assert hk.starter_chants(level, "artificer") == [_starter("Artificer")]
    for spelling in ("Daynight mage", "Daynight Mage", "Daynight"):
        assert hk.starter_chants(level, spelling) == [_starter("Daynight mage")]
    assert hk.starter_chants(level, "Wordwright") == []
    assert hk.class_of("Healthy; Class: none; ControlledBy: Player") == "none"


def _set_class(sid, cls):
    session = main_module._sessions[sid]["orchestrator"].session
    body = session.current_objects["PlayerBody"]
    # The mock start drops "Class:"; write the class the way the model would.
    state = body["state"].replace("Class: none", "").rstrip("; ")
    body["state"] = f"{state}; Class: {cls}"
    main_module._hotkeys_after_tick(main_module._sessions[sid])


def _with_first_empty(slots, text):
    out = list(slots)
    out[out.index("")] = text
    return out


async def _cmd(client, sid, host, text="look"):
    r = await client.post(f"/sessions/{sid}/command?use_mock=true", json={"command": text}, headers=host)
    assert r.status_code == 200, r.text
    return r.json()


async def test_starter_chant_fills_first_empty_slot_only_after_class_pick_once():
    async with _client() as client:
        sid, host, state = await _started(client)
        assert state["hotkeys"] == hk.DEFAULT_SLOTS
        assert (await _cmd(client, sid, host))["hotkeys"] == hk.DEFAULT_SLOTS  # still Class: none
        _set_class(sid, "Artificer")
        slots = (await client.get(f"/sessions/{sid}/state", headers=host)).json()["hotkeys"]
        assert slots == _with_first_empty(hk.DEFAULT_SLOTS, _starter("Artificer"))
        # Repeated state updates and ticks do not add it again.
        main_module._hotkeys_after_tick(main_module._sessions[sid])
        await _cmd(client, sid, host)
        slots = (await client.get(f"/sessions/{sid}/state", headers=host)).json()["hotkeys"]
        assert slots.count(_starter("Artificer")) == 1
        # A new run clears it and allows a starter chant again.
        r = await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level=98_magic_template", headers=host)
        assert r.json()["hotkeys"] == hk.DEFAULT_SLOTS
        _set_class(sid, "Daynight mage")
        slots = (await client.get(f"/sessions/{sid}/state", headers=host)).json()["hotkeys"]
        assert slots == _with_first_empty(hk.DEFAULT_SLOTS, _starter("Daynight mage"))


async def test_starter_chant_skips_a_slot_the_player_already_filled():
    async with _client() as client:
        sid, host, _ = await _started(client)
        mine = ["my own chant"] + hk.DEFAULT_SLOTS[1:]
        await client.post(f"/sessions/{sid}/hotkeys", json={"slots": mine}, headers=host)
        _set_class(sid, "Elementalist")
        slots = (await client.get(f"/sessions/{sid}/state", headers=host)).json()["hotkeys"]
        assert slots == _with_first_empty(mine, _starter("Elementalist"))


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
        r = await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level=98_magic_template", headers=host)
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


REALM_HOTKEYS = [
    "Attack the nearest creature",
    "Dodge away from the nearest threat",
    "Hide in the nearest cover",
    "Look around",
] + [""] * 5


@pytest.mark.asyncio
async def test_one_tool_start_and_reset_use_realm_hotkeys():
    async with _client() as client:
        sid, host, state = await _started(client, level="00_one_tool")
        assert state["hotkeys"] == REALM_HOTKEYS
        await client.post(f"/sessions/{sid}/hotkeys", json={"slots": ["custom"]}, headers=host)
        r = await client.post(f"/sessions/{sid}/hotkeys", json={"reset": True}, headers=host)
        assert r.json()["hotkeys"] == REALM_HOTKEYS


@pytest.mark.asyncio
async def test_oakhaven_new_player_and_reset_honor_realm_hotkeys(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    async with _client() as client:
        created = (await client.post("/sessions", json={"player_token": "hk-new-tok"})).json()
        sid = created["session_id"]
        host = {"X-Member-Id": created["member_id"]}
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "hk-new-tok", "display_name": "HotkeyNew"},
            headers=host,
        )
        assert started.status_code == 200, started.text
        assert started.json()["hotkeys"] == REALM_HOTKEYS
        await client.post(f"/sessions/{sid}/hotkeys", json={"slots": ["saved custom"]}, headers=host)
        reset = await client.post(f"/sessions/{sid}/hotkeys", json={"reset": True}, headers=host)
        assert reset.json()["hotkeys"] == REALM_HOTKEYS


@pytest.mark.asyncio
async def test_oakhaven_saved_character_keeps_hotkeys(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    async with _client() as client:
        created = (await client.post("/sessions", json={"player_token": "hk-keep-tok"})).json()
        sid = created["session_id"]
        host = {"X-Member-Id": created["member_id"]}
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "hk-keep-tok", "display_name": "HotkeyKeep"},
            headers=host,
        )
        assert started.status_code == 200, started.text
        resume = started.json()["resume_code"]
        kept = ["my kept slot"] + [""] * 8
        await client.post(f"/sessions/{sid}/hotkeys", json={"slots": kept}, headers=host)
        # Checkpoint by starting again on the same token after the slots were saved on the seat.
        from core.api import persistent_runtime as pw
        entry = main_module._sessions[sid]
        pw.save_player_from_room(sid, entry)
        created2 = (await client.post("/sessions", json={"player_token": "hk-keep-tok"})).json()
        sid2 = created2["session_id"]
        host2 = {"X-Member-Id": created2["member_id"]}
        again = await client.post(
            f"/sessions/{sid2}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "hk-keep-tok", "resume_code": resume, "display_name": "HotkeyKeep"},
            headers=host2,
        )
        assert again.status_code == 200, again.text
        assert again.json()["hotkeys"] == kept
