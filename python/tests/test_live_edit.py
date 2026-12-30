"""Live scene edits: the editor's change merges into the running room (core.api.live_edit)."""

import asyncio
import copy

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.api.behaviors_moderation import ModerationResult
from core.api.live_edit import compute_live_patch, designer_note
from core.main import app


@pytest.fixture(autouse=True)
def _no_real_models(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setenv("TICK_SPECULATE", "off")


def _room():
    return {
        "level_name": "room",
        "Behaviors": {"Movement": "Move one tile.", "Guard": "The guard watches."},
        "Objects": {
            "PlayerBody": {"z_index": 500, "in_grid": True, "state": "health 20/20", "sprite_description": "hero"},
            "Floor": {"z_index": 10, "in_grid": True, "fill_cell": True, "state": "stone", "sprite_description": "floor"},
            "Crate": {"z_index": 150, "in_grid": True, "state": "closed", "sprite_description": "crate"},
            "Statue": {"z_index": 150, "in_grid": True, "state": "still", "sprite_description": "statue"},
        },
        "Grid": [
            ["Floor", "Floor;Crate", "Floor"],
            ["Floor;PlayerBody", "Floor", "Floor;Statue"],
        ],
        "InitialMessage": "You wake up.",
        "PlayerInstructions": "Type actions.",
    }


def _live_from(base):
    return {"Behaviors": copy.deepcopy(base["Behaviors"]), "Objects": copy.deepcopy(base["Objects"]),
            "States": {k: v["state"] for k, v in base["Objects"].items()}, "Grid": copy.deepcopy(base["Grid"])}


def _played(base):
    """The live world after some play since Load Current."""
    live = _live_from(base)
    live["Objects"]["PlayerBody"]["state"] = "health 12/20"
    live["States"]["PlayerBody"] = "health 12/20"
    live["Objects"]["Statue"]["state"] = "cracked"
    live["States"]["Statue"] = "cracked"
    live["Objects"]["Floor_cracked_0_2"] = {"z_index": 10, "in_grid": True, "state": "cracked", "sprite_description": "cracked floor"}
    live["Objects"]["Ghost"] = {"z_index": 400, "in_grid": True, "state": "hidden", "sprite_description": ""}
    live["Grid"][1][0] = "Floor"
    live["Grid"][1][1] = "Floor;PlayerBody;Ghost"
    live["Grid"][0][2] = "Floor_cracked_0_2"
    return live


def test_scene_llm_and_tick_arrival_follow_the_editor():
    base = _room()
    edited = copy.deepcopy(base)
    edited["LLM"] = {"provider": "cerebras", "model": "inkling-2-small", "reasoning_effort": "low"}
    edited["TickArrival"] = {
        "provider": "cerebras", "model": "inkling-2-small",
        "reasoning_effort": "medium", "thinking": "on",
    }
    edited["TickSpeculate"] = False
    patch = compute_live_patch(base, edited, _live_from(base), _room())
    assert patch.template["LLM"]["reasoning_effort"] == "low"
    assert patch.template["TickArrival"]["thinking"] == "on"
    assert patch.template["TickSpeculate"] is False
    assert "changed LLM" in patch.applied and "changed TickArrival" in patch.applied
    assert "changed TickSpeculate" in patch.applied

    cleared = copy.deepcopy(edited)
    cleared.pop("LLM")
    cleared.pop("TickArrival")
    cleared.pop("TickSpeculate")
    undo = compute_live_patch(edited, cleared, _live_from(edited), edited)
    assert "LLM" not in undo.template and "TickArrival" not in undo.template
    assert "TickSpeculate" not in undo.template


def test_untouched_play_changes_survive_and_touched_field_wins():
    base = _room()
    edited = copy.deepcopy(base)
    edited["Objects"]["Crate"]["state"] = "open, empty"
    patch = compute_live_patch(base, edited, _played(base), _room())
    assert patch.objects["Crate"]["state"] == "open, empty"
    assert patch.states["Crate"] == "open, empty"
    assert patch.objects["Statue"]["state"] == "cracked"  # play wins where the designer did not touch
    assert patch.states["PlayerBody"] == "health 12/20"
    assert patch.applied == ["changed Crate (state)"]
    assert patch.conflicts == []


def test_touched_field_changed_in_play_is_a_conflict_and_the_edit_wins():
    base = _room()
    edited = copy.deepcopy(base)
    edited["Objects"]["Statue"]["state"] = "glowing"
    patch = compute_live_patch(base, edited, _played(base), _room())
    assert patch.objects["Statue"]["state"] == "glowing"
    assert any("Statue.state" in c for c in patch.conflicts)


def test_split_and_hidden_objects_and_player_position_are_kept():
    base = _room()
    edited = copy.deepcopy(base)
    edited["Grid"][0][0] = "Floor;Crate"  # designer adds a second crate tile
    patch = compute_live_patch(base, edited, _played(base), _room())
    assert "Floor_cracked_0_2" in patch.objects and "Ghost" in patch.objects
    assert patch.grid[0][2] == "Floor_cracked_0_2"
    assert patch.grid[1][1] == "Floor;PlayerBody;Ghost"  # the player stays where play put them
    assert patch.grid[1][0] == "Floor"  # the base's player cell does not get the player back
    assert patch.grid[0][0] == "Floor;Crate"


def test_edited_cell_under_the_player_keeps_the_player():
    base = _room()
    live = _live_from(base)
    edited = copy.deepcopy(base)
    edited["Grid"][1][0] = "Grass;PlayerBody"
    patch = compute_live_patch(base, edited, live, _room())
    assert patch.grid[1][0] == "Grass;PlayerBody"


def test_designer_can_move_the_player():
    base = _room()
    edited = copy.deepcopy(base)
    edited["Grid"][1][0] = "Floor"
    edited["Grid"][0][0] = "Floor;PlayerBody"
    patch = compute_live_patch(base, edited, _played(base), _room())
    assert patch.grid[0][0] == "Floor;PlayerBody"
    assert "PlayerBody" not in patch.grid[1][1]
    assert "moved the player" in patch.applied


def test_deleted_object_leaves_objects_states_and_cells():
    base = _room()
    edited = copy.deepcopy(base)
    del edited["Objects"]["Crate"]
    edited["Grid"][0][1] = "Floor"
    patch = compute_live_patch(base, edited, _played(base), _room())
    assert "Crate" not in patch.objects and "Crate" not in patch.states
    assert all("Crate" not in c for row in patch.grid for c in row)
    assert "Crate" not in patch.template["Objects"]


def test_object_deleted_in_play_is_recreated_by_an_edit():
    base = _room()
    live = _played(base)
    del live["Objects"]["Crate"]
    edited = copy.deepcopy(base)
    edited["Objects"]["Crate"]["state"] = "new crate"
    patch = compute_live_patch(base, edited, live, _room())
    assert patch.objects["Crate"]["state"] == "new crate"
    assert any("removed during play" in c for c in patch.conflicts)


def test_cell_changed_in_play_and_edited_takes_the_edit():
    base = _room()
    edited = copy.deepcopy(base)
    edited["Grid"][0][2] = "Floor;Crate"
    patch = compute_live_patch(base, edited, _played(base), _room())
    assert patch.grid[0][2] == "Floor;Crate"
    assert any("cell 0,2" in c for c in patch.conflicts)


def test_template_gets_design_changes_without_play_state():
    base = _room()
    edited = copy.deepcopy(base)
    edited["Objects"]["Crate"]["sprite_description"] = "iron crate"
    edited["Behaviors"]["Guard"] = "The guard sleeps."
    edited["InitialMessage"] = "You wake up in a cell."
    patch = compute_live_patch(base, edited, _played(base), _room())
    t = patch.template
    assert t["Objects"]["Crate"]["sprite_description"] == "iron crate"
    assert t["Objects"]["Statue"]["state"] == "still"  # play state stays out of the overlay
    assert "Floor_cracked_0_2" not in t["Objects"] and "Ghost" not in t["Objects"]
    assert t["Grid"] == _room()["Grid"]
    assert t["Behaviors"]["Guard"] == "The guard sleeps."
    assert t["InitialMessage"] == "You wake up in a cell."
    assert patch.initial_message == "You wake up in a cell."


def test_no_change_means_nothing_applied():
    base = _room()
    patch = compute_live_patch(base, copy.deepcopy(base), _played(base), _room())
    assert patch.applied == [] and patch.conflicts == []


# ---------------------------------------------------------------- API


async def _ok_moderation(behaviors):
    return ModerationResult(approved=True, reason="")


async def _started(client, level="01_treasure_dungeon"):
    sid = (await client.post("/sessions")).json()["session_id"]
    r = await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level={level}")
    assert r.status_code == 200
    return sid


def _player_cells(grid):
    return [(y, x) for y, row in enumerate(grid) for x, c in enumerate(row) if "PlayerBody" in c.split(";")]


def _some_object(snap):
    return next(k for k, v in snap["Objects"].items() if k != "PlayerBody" and isinstance(v, dict) and "state" in v)


@pytest.mark.asyncio
async def test_live_apply_keeps_the_run_and_bumps_versions(monkeypatch):
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = await _started(client)
        before = (await client.get(f"/sessions/{sid}/state")).json()
        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        assert snap["base_id"] and snap["edit_version"] == 0
        session = main_module._sessions[sid]["orchestrator"].session
        # Play moved on after Load Current: the player's state changed.
        session.current_states["PlayerBody"] = "bruised"
        session.current_objects["PlayerBody"]["state"] = "bruised"
        name = _some_object(snap)
        body = copy.deepcopy(snap)
        body["Objects"][name]["state"] = "edited live"
        body["mode"] = "live"
        r = await client.post(f"/sessions/{sid}/level/apply", json=body)
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["mode"] == "live" and out["applied"] == [f"changed {name} (state)"]
        state = out["state"]
        assert state["turn_number"] == before["turn_number"]
        assert _player_cells(state["grid"]) == _player_cells(before["grid"])
        assert state["objects"][name]["state"] == "edited live"
        assert state["objects"]["PlayerBody"]["state"] == "bruised"
        assert state["narrative"] == main_module._sessions[sid]["last_narrative"]  # no intro again
        after = (await client.get(f"/sessions/{sid}/state")).json()
        assert after["edit_version"] == before["edit_version"] + 1
        assert after["world_version"] == before["world_version"] + 1

        # The old base is stale now.
        r = await client.post(f"/sessions/{sid}/level/apply", json=body)
        assert r.status_code == 409
        r = await client.post(f"/sessions/{sid}/level/apply", json={**body, "base_id": "nope"})
        assert r.status_code == 409


@pytest.mark.asyncio
async def test_designer_note_reaches_the_next_prompt_once(monkeypatch):
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = await _started(client)
        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        name = _some_object(snap)
        body = {**copy.deepcopy(snap), "mode": "live"}
        body["Objects"][name]["state"] = "edited live"
        assert (await client.post(f"/sessions/{sid}/level/apply", json=body)).status_code == 200
        session = main_module._sessions[sid]["orchestrator"].session
        assert "Designer edit" in session.build_turn_prompt("look")
        version = main_module._sessions[sid]["world_version"]
        r = await client.post(f"/sessions/{sid}/command?use_mock=true", json={"command": "look around"})
        assert r.status_code == 200
        assert r.json()["world_version"] == version + 1
        assert session.designer_note == ""
        assert "Designer edit" not in session.build_turn_prompt("look")


@pytest.mark.asyncio
async def test_recompute_refused_after_an_edit_until_the_next_tick(monkeypatch):
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    monkeypatch.setattr("core.main.realm_recompute_enabled", lambda level: True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = await _started(client)
        await client.post(f"/sessions/{sid}/command?use_mock=true", json={"command": "look around"})
        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        body = {**copy.deepcopy(snap), "mode": "live"}
        body["Objects"][_some_object(snap)]["state"] = "edited live"
        assert (await client.post(f"/sessions/{sid}/level/apply", json=body)).status_code == 200
        r = await client.post(f"/sessions/{sid}/recompute?use_mock=true")
        assert r.status_code == 409
        await client.post(f"/sessions/{sid}/command?use_mock=true", json={"command": "look again"})
        r = await client.post(f"/sessions/{sid}/recompute?use_mock=true")
        assert r.status_code == 200


@pytest.mark.asyncio
async def test_live_apply_waits_for_a_tick_and_cancels_speculation(monkeypatch):
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = await _started(client)
        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        body = {**copy.deepcopy(snap), "mode": "live"}
        body["Objects"][_some_object(snap)]["state"] = "edited live"

        spec = main_module._Speculation("wait", "fingerprint")
        spec.task = asyncio.ensure_future(asyncio.sleep(60))
        main_module._speculations[sid] = spec
        main_module._sessions[sid]["chain_pending"] = "wait"

        lock = main_module._turn_lock(sid)
        await lock.acquire()  # a tick in flight
        task = asyncio.ensure_future(client.post(f"/sessions/{sid}/level/apply", json=body))
        await asyncio.sleep(0.2)
        assert not task.done()
        lock.release()
        r = await task
        assert r.status_code == 200
        assert sid not in main_module._speculations
        await asyncio.sleep(0)
        assert spec.task.cancelled()
        assert main_module._sessions[sid]["chain_pending"] == "wait"  # the chain goes on
        assert r.json()["state"]["pending_actions"] == "wait"


@pytest.mark.asyncio
async def test_other_level_keeps_the_replace_path(monkeypatch):
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = await _started(client)
        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        body = {**copy.deepcopy(snap), "mode": "live", "level_name": "my_other_room", "InitialMessage": "Other room."}
        r = await client.post(f"/sessions/{sid}/level/apply", json=body)
        assert r.status_code == 200 and r.json()["mode"] == "replace"
        state = (await client.get(f"/sessions/{sid}/state")).json()
        assert state["level_name"] == "my_other_room" and state["narrative"] == "Other room."
        # Without mode "live" (a copy that did not come from Load Current) the room is replaced too.
        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        r = await client.post(f"/sessions/{sid}/level/apply", json={**snap, "InitialMessage": "Again."})
        assert r.json()["mode"] == "replace"
        assert (await client.get(f"/sessions/{sid}/state")).json()["narrative"] == "Again."


@pytest.mark.asyncio
async def test_moderation_still_rejects_a_live_apply(monkeypatch):
    async def reject(behaviors):
        return ModerationResult(approved=False, reason="nope")

    monkeypatch.setattr("core.main.moderate_behaviors", reject)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = await _started(client)
        snap = (await client.get(f"/sessions/{sid}/level-snapshot")).json()
        name = _some_object(snap)
        body = {**copy.deepcopy(snap), "mode": "live"}
        body["Objects"][name]["state"] = "edited live"
        r = await client.post(f"/sessions/{sid}/level/apply", json=body)
        assert r.status_code == 422
        session = main_module._sessions[sid]["orchestrator"].session
        assert session.current_objects[name]["state"] != "edited live"
        assert main_module._sessions[sid].get("edit_version", 0) == 0


def test_designer_note_is_short():
    note = designer_note(["changed Crate (state)"] * 500)
    assert len(note) < 1500 and note.startswith("Designer edit")
