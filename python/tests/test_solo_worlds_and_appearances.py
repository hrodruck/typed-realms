"""Behavior tests for private solo worlds, sharing, world drop on end, and realm appearances."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from PIL import Image

from core.api import persistent_runtime as pw
from core.engine import TurnOrchestrator
from core.main import app
from core.persistence.world_store import get_world_store


def _pw_end_response(body: str, *, won: bool):
    def reply(self, player_input: str) -> str:
        return json.dumps({
            "player_view": f"{body} finishes the run.",
            "object_updates": {},
            "grid_delta": {},
            "ending_status": {
                "HasEnded": True,
                "HasWon": won,
                "HasLost": not won,
                "EndedPlayers": [body],
                "Transitions": [],
            },
        })
    return reply


@pytest.mark.asyncio
async def test_prompt_warrior_default_creates_separate_private_worlds_and_resume_returns(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        s1 = (await client.post("/sessions", json={"player_token": "pw-p1", "display_name": "Alice"})).json()["session_id"]
        s2 = (await client.post("/sessions", json={"player_token": "pw-p2", "display_name": "Bob"})).json()["session_id"]
        r1 = await client.post(
            f"/sessions/{s1}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": "pw-p1", "display_name": "Alice"},
        )
        r2 = await client.post(
            f"/sessions/{s2}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": "pw-p2", "display_name": "Bob"},
        )
        assert r1.status_code == 200 and r2.status_code == 200
        d1, d2 = r1.json(), r2.json()
        w1, w2 = d1["persistent_world"], d2["persistent_world"]
        assert w1.startswith("prompt_warrior__")
        assert w2.startswith("prompt_warrior__")
        assert w1 != w2
        assert d1["persistent_world_shared"] is False
        assert d2["persistent_world_shared"] is False
        assert store.is_world_shared(w1) is False
        assert store.is_world_shared(w2) is False

        # Reloading with resume code (and no ?world=) returns Alice to her private world.
        resume1 = d1["resume_code"]
        s1_reload = (await client.post("/sessions", json={"resume_code": resume1})).json()["session_id"]
        r1_reload = await client.post(
            f"/sessions/{s1_reload}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"resume_code": resume1},
        )
        assert r1_reload.status_code == 200
        assert r1_reload.json()["persistent_world"] == w1
        assert r1_reload.json()["persistent_world_shared"] is False


@pytest.mark.asyncio
async def test_prompt_warrior_explicit_world_param_shares(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        s1 = (await client.post("/sessions", json={"player_token": "sh-1", "display_name": "Ann", "world": "teamx"})).json()["session_id"]
        s2 = (await client.post("/sessions", json={"player_token": "sh-2", "display_name": "Ben", "world": "teamx"})).json()["session_id"]
        r1 = await client.post(
            f"/sessions/{s1}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": "sh-1", "display_name": "Ann", "world": "teamx"},
        )
        r2 = await client.post(
            f"/sessions/{s2}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": "sh-2", "display_name": "Ben", "world": "teamx"},
        )
        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.json()["persistent_world"] == "prompt_warrior__teamx"
        assert r2.json()["persistent_world"] == "prompt_warrior__teamx"
        assert r1.json()["persistent_world_shared"] is True
        assert r2.json()["persistent_world_shared"] is True


@pytest.mark.asyncio
async def test_enabling_sharing_and_joining_via_link_mark_world_shared(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # 1. Explicit share button (POST /sessions/{id}/share)
        c1 = (await client.post("/sessions", json={"player_token": "en-1", "display_name": "Cara"})).json()
        s1, m1 = c1["session_id"], c1["member_id"]
        r1 = await client.post(
            f"/sessions/{s1}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": "en-1", "display_name": "Cara"},
        )
        w1 = r1.json()["persistent_world"]
        assert r1.json()["persistent_world_shared"] is False

        sh = await client.post(f"/sessions/{s1}/share", headers={"X-Member-Id": m1})
        assert sh.status_code == 200
        assert sh.json() == {"persistent_world": w1, "persistent_world_shared": True}
        assert store.is_world_shared(w1) is True
        st1 = (await client.get(f"/sessions/{s1}/state")).json()
        assert st1["persistent_world_shared"] is True

        # Another player opening ?world=<shard> joins that exact world.
        shard = w1.split("__", 1)[1]
        s2 = (await client.post("/sessions", json={"player_token": "en-2", "display_name": "Dan", "world": shard})).json()["session_id"]
        r2 = await client.post(
            f"/sessions/{s2}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": "en-2", "display_name": "Dan", "world": shard},
        )
        assert r2.status_code == 200
        assert r2.json()["persistent_world"] == w1
        assert r2.json()["persistent_world_shared"] is True

        # 2. Joining a still-private world via /join link also marks it shared.
        c3 = (await client.post("/sessions", json={"player_token": "en-3", "display_name": "Eva"})).json()
        s3 = c3["session_id"]
        r3 = await client.post(
            f"/sessions/{s3}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": "en-3", "display_name": "Eva"},
        )
        w3 = r3.json()["persistent_world"]
        assert store.is_world_shared(w3) is False
        j = await client.post(f"/sessions/{s3}/join", json={"name": "Finn"})
        assert j.status_code == 200
        assert store.is_world_shared(w3) is True
        assert j.json()["state"]["persistent_world"] == w3
        assert j.json()["state"]["persistent_world_shared"] is True


@pytest.mark.asyncio
async def test_oakhaven_default_joins_shared_world(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        s1 = (await client.post("/sessions", json={"player_token": "oak-1", "display_name": "Gale"})).json()["session_id"]
        s2 = (await client.post("/sessions", json={"player_token": "oak-2", "display_name": "Hana"})).json()["session_id"]
        r1 = await client.post(
            f"/sessions/{s1}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "oak-1", "display_name": "Gale"},
        )
        r2 = await client.post(
            f"/sessions/{s2}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "oak-2", "display_name": "Hana"},
        )
        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.json()["persistent_world"] == "oakhaven"
        assert r2.json()["persistent_world"] == "oakhaven"
        assert r1.json()["persistent_world_shared"] is True
        assert r2.json()["persistent_world_shared"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("won", [False, True])
async def test_private_world_end_drops_whole_world_and_fresh_starts(monkeypatch, won):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        tok = f"priv-end-{int(won)}"
        s1 = (await client.post("/sessions", json={"player_token": tok, "display_name": "Iris"})).json()["session_id"]
        r1 = await client.post(
            f"/sessions/{s1}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": tok, "display_name": "Iris"},
        )
        assert r1.status_code == 200
        old_world = r1.json()["persistent_world"]
        resume = r1.json()["resume_code"]
        assert r1.json()["persistent_world_shared"] is False

        # Mutate the room and also save a second room in this private world to confirm all rooms drop.
        room = pw.room_entry_for(s1)
        room["session"].current_objects["CustomRelic"] = {
            "z_index": 100, "in_grid": False, "state": "scratched into stone", "sprite_description": "relic"
        }
        pw.checkpoint_room(old_world, "00_prompt_warrior")
        store.save_room(old_world, "prompt_warrior_east", {"Objects": {"Mark": {"state": "old"}}}, [])
        assert store.get_room(old_world, "00_prompt_warrior") is not None
        assert store.get_room(old_world, "prompt_warrior_east") is not None

        body = main_module._sessions[s1]["members"][0]["body"]
        monkeypatch.setattr(TurnOrchestrator, "_get_mock_turn_response", _pw_end_response(body, won=won))
        tick = await client.post(f"/sessions/{s1}/command?use_mock=true", json={"command": "wait"})
        assert tick.status_code == 200
        assert tick.json()["has_ended"] is True
        assert tick.json()["has_won"] is won
        assert tick.json()["has_lost"] is (not won)

        # Entire old private world and all its rooms are gone.
        assert store.get_world(old_world) is None
        assert store.get_room(old_world, "00_prompt_warrior") is None
        assert store.get_room(old_world, "prompt_warrior_east") is None

        # Saved player now points to a brand-new private world at the entry room.
        saved = store.get_player(tok)
        assert saved is not None
        assert saved["resume_code"] == resume
        new_world = saved["world_id"]
        assert new_world != old_world
        assert new_world.startswith("prompt_warrior__")
        assert store.is_world_shared(new_world) is False

        await client.post(f"/sessions/{s1}/close")

        # START FRESH opens the brand-new private world with clean room state (no CustomRelic).
        s2 = (await client.post("/sessions", json={"player_token": tok, "resume_code": resume})).json()["session_id"]
        r2 = await client.post(
            f"/sessions/{s2}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": tok, "resume_code": resume},
        )
        assert r2.status_code == 200
        assert r2.json()["persistent_world"] == new_world
        assert r2.json()["persistent_world_shared"] is False
        assert "CustomRelic" not in (r2.json().get("objects") or {})


@pytest.mark.asyncio
async def test_shared_world_end_resets_only_player_not_world(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        tok = "shared-end-1"
        s1 = (await client.post("/sessions", json={"player_token": tok, "display_name": "Jude", "world": "keepme"})).json()["session_id"]
        r1 = await client.post(
            f"/sessions/{s1}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": tok, "display_name": "Jude", "world": "keepme"},
        )
        world_id = r1.json()["persistent_world"]
        assert world_id == "prompt_warrior__keepme"
        assert r1.json()["persistent_world_shared"] is True

        room = pw.room_entry_for(s1)
        room["session"].current_objects["SharedMarker"] = {
            "z_index": 100, "in_grid": False, "state": "still here", "sprite_description": "marker"
        }
        pw.checkpoint_room(world_id, "00_prompt_warrior")

        body = main_module._sessions[s1]["members"][0]["body"]
        monkeypatch.setattr(TurnOrchestrator, "_get_mock_turn_response", _pw_end_response(body, won=True))
        tick = await client.post(f"/sessions/{s1}/command?use_mock=true", json={"command": "wait"})
        assert tick.status_code == 200
        assert tick.json()["has_ended"] is True

        # The shared world and its room state remain intact; only the player reset.
        assert store.get_world(world_id) is not None
        saved_room = store.get_room(world_id, "00_prompt_warrior")
        assert saved_room is not None
        assert "SharedMarker" in (saved_room["level"].get("Objects") or {})
        assert store.get_player(tok)["world_id"] == world_id


@pytest.mark.asyncio
async def test_legacy_default_prompt_warrior_player_stays_in_their_world(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    store.ensure_world("prompt_warrior", {"world": "prompt_warrior"})
    store.save_player({
        "player_token": "legacy-tok",
        "resume_code": "PRO-OLD1",
        "world_id": "prompt_warrior",
        "display_name": "OldHero",
        "language": "English",
        "current_room": "00_prompt_warrior",
        "body_state": "Healthy warrior (health 15/15); armored; ControlledBy: OldHero",
        "sprite_description": "armored adventurer",
        "inventory": [],
        "hotkeys": [],
        "hotkey_class": "",
        "last_seen": 1.0,
    })
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        s1 = (await client.post("/sessions", json={"resume_code": "PRO-OLD1"})).json()["session_id"]
        r1 = await client.post(
            f"/sessions/{s1}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"resume_code": "PRO-OLD1"},
        )
        assert r1.status_code == 200
        assert r1.json()["persistent_world"] == "prompt_warrior"
        assert r1.json()["persistent_world_shared"] is True


@pytest.mark.asyncio
async def test_oakhaven_and_pw_new_players_request_realm_specific_sprites(monkeypatch, tmp_path):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    import core.main as main_module
    from core.sprites import sprite_manager

    captured: list[str] = []
    fake_img = Image.new("RGBA", (64, 64), (100, 120, 140, 255))

    class _FakeMgr:
        _cache_dir = tmp_path
        _runware_cost = 0.0013

        async def _call_imagine(self, description: str):
            captured.append(description)
            return SimpleNamespace(image=fake_img)

    fake_mgr = _FakeMgr()
    monkeypatch.setattr(sprite_manager, "get_sprite_manager", lambda: fake_mgr)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        # Oakhaven new player -> adventurer description from 10_oakhaven_square.json
        s_oak = (await client.post("/sessions", json={"player_token": "oak-look-1", "display_name": "Kira"})).json()["session_id"]
        r_oak = await client.post(
            f"/sessions/{s_oak}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "oak-look-1", "display_name": "Kira"},
        )
        assert r_oak.status_code == 200
        await asyncio.sleep(0.05)
        assert len(captured) == 1
        assert captured[0].startswith("adventurer in ")
        assert "empty-handed with no weapons, shields, or carried items" in captured[0]

        # Prompt Warrior new player -> knight description from 00_prompt_warrior.json
        s_pw = (await client.post("/sessions", json={"player_token": "pw-look-1", "display_name": "Liam"})).json()["session_id"]
        r_pw = await client.post(
            f"/sessions/{s_pw}/start?use_mock=true&starting_level=00_prompt_warrior",
            json={"player_token": "pw-look-1", "display_name": "Liam"},
        )
        assert r_pw.status_code == 200
        await asyncio.sleep(0.05)
        assert len(captured) == 2
        assert captured[1].startswith("knight in ")
        assert "empty-handed with no weapons, shields, or carried items" in captured[1]
        assert main_module._sessions[s_oak] is not None
