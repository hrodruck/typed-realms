"""Shared-world runtime: per-player transitions and custom-level isolation."""

from __future__ import annotations

import asyncio
import json
import copy
import sqlite3
import time

import pytest
from httpx import ASGITransport, AsyncClient

from core.api import persistent_runtime as pw
from core.api.persistent_world import resolve_world_id, room_session_id
from core.engine import GameSession, TurnOrchestrator
from core.levels import LevelRepository
from core.main import app
from core.persistence.world_store import DuplicateDisplayNameError, WorldStore, get_world_store


CUSTOM_LEVEL = {
    "level_name": "custom_spoof_town",
    "Entrypoint": True,
    "PersistentWorld": {"world": "oakhaven"},
    "InitialMessage": "A private copy of a town square.",
    "PlayerInstructions": "Look around.",
    "Behaviors": {"General": "Follow the specific rule."},
    "Objects": {
        "PlayerBody": {
            "z_index": 500,
            "in_grid": True,
            "state": "Healthy traveler (health 20/20); RigidBody; ControlledBy: Player",
            "sprite_description": "traveler",
        },
        "Floor": {
            "z_index": 10,
            "in_grid": True,
            "fill_cell": True,
            "state": "stone",
            "sprite_description": "stone floor",
        },
    },
    "Grid": [["Floor", "Floor;PlayerBody"], ["Floor", "Floor"]],
}


def _make_entry(room_sid: str):
    repo = LevelRepository("levels")
    session = GameSession(repo)
    orchestrator = TurnOrchestrator(session, llm_client=None, session_id=room_sid)
    return {
        "session": session,
        "orchestrator": orchestrator,
        "turn": 1,
        "members": [],
        "room_history": [],
    }


def test_per_player_room_transition_leaves_others_behind():
    repo = LevelRepository("levels")
    store = get_world_store()
    alice = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "a", "name": "Alice", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    bob = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "b", "name": "Bob", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="alice",
        player_entry=alice,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="alice-tok", display_name="Alice", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    pw.join_room(
        player_session_id="bob",
        player_entry=bob,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="bob-tok", display_name="Bob", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    square = pw.room_entry_for("alice")
    assert square is pw.room_entry_for("bob")
    assert "Alice" in str(square["session"].current_objects)
    dest = pw.move_player(
        player_session_id="alice",
        player_entry=alice,
        dest_room="oakhaven_market",
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    assert dest == "oakhaven_market"
    assert pw.player_meta("alice")["room_id"] == "oakhaven_market"
    assert pw.player_meta("bob")["room_id"] == "10_oakhaven_square"
    bob_room = pw.room_entry_for("bob")
    alice_room = pw.room_entry_for("alice")
    assert bob_room is not alice_room
    bob_bodies = [k for k, obj in bob_room["session"].current_objects.items() if isinstance(obj, dict) and "ControlledBy: Bob" in str(obj.get("state", ""))]
    alice_in_square = [k for k, obj in bob_room["session"].current_objects.items() if isinstance(obj, dict) and "ControlledBy: Alice" in str(obj.get("state", ""))]
    assert bob_bodies
    assert not alice_in_square
    saved_alice = store.get_player("alice-tok")
    saved_bob = store.get_player("bob-tok")
    assert saved_alice["current_room"] == "oakhaven_market"
    assert saved_bob["current_room"] == "10_oakhaven_square"


def test_first_join_places_arriver_and_transition_does_not_preplace():
    """First-ever world join still uses the starter tile; a later room change does not."""
    from core.api.persistent_world import body_on_grid, body_tile

    repo = LevelRepository("levels")
    store = get_world_store()
    entry = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "a", "name": "Ada", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="ada",
        player_entry=entry,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="ada-tok", display_name="Ada", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    square = pw.room_entry_for("ada")
    body = entry["members"][0]["body"]
    starter = body_tile(square["session"].current_grid, body)
    assert starter is not None
    spawn = square.get("spawn_tile") or getattr(square["session"], "persistent_spawn_tile", None)
    if spawn is not None:
        assert starter == tuple(spawn) or body_on_grid(square["session"].current_grid, body)

    dest = pw.move_player(
        player_session_id="ada",
        player_entry=entry,
        dest_room="oakhaven_market",
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    assert dest == "oakhaven_market"
    market = pw.room_entry_for("ada")
    arriver = entry["members"][0]["body"]
    inventory = entry["members"][0]["inventory"]
    assert arriver in market["session"].current_objects
    assert inventory in market["session"].current_objects
    assert not body_on_grid(market["session"].current_grid, arriver)


def test_empty_room_join_keeps_display_name_body_key():
    repo = LevelRepository("levels")
    store = get_world_store()
    entry = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "m", "name": "Mira", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="mira",
        player_entry=entry,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="mira-empty", display_name="Mira", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    assert entry["members"][0]["body"] == "Mira"
    assert entry["members"][0]["inventory"] == "Mira_Inventory"
    objects = pw.room_entry_for("mira")["session"].current_objects
    assert "Mira" in objects
    assert "Mira_Inventory" in objects
    assert "Player_1" not in objects


@pytest.mark.asyncio
async def test_custom_level_persistent_world_stays_isolated(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    before_world = store.get_world("oakhaven")
    before_room = store.get_room("oakhaven", "custom_spoof_town")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/sessions", json={"player_token": "spoof-tok", "language": "English"})
        assert created.status_code == 200
        sid = created.json()["session_id"]
        synced = await client.post(
            f"/sessions/{sid}/levels/sync",
            json={"levels": {"custom_spoof_town": copy.deepcopy(CUSTOM_LEVEL)}},
        )
        assert synced.status_code == 200
        assert "custom_spoof_town" in synced.json()["registered"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=custom_spoof_town",
            json={"player_token": "spoof-tok", "language": "English"},
        )
        assert started.status_code == 200
        state = started.json()
        assert state.get("persistent_world", "") == ""
        assert state.get("resume_code", "") == ""
        assert state["level_name"] == "custom_spoof_town"

    assert store.get_world("oakhaven") == before_world
    assert store.get_room("oakhaven", "custom_spoof_town") is before_room
    assert store.get_player("spoof-tok") is None
    assert store.list_players_in_room("oakhaven", "10_oakhaven_square") == []


@pytest.mark.asyncio
async def test_midgame_language_switch_persistent_world(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/sessions",
            json={"player_token": "lang-tok", "language": "English"},
        )
        assert created.status_code == 200
        sid = created.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "lang-tok", "language": "English"},
        )
        assert started.status_code == 200
        english = started.json()
        assert english.get("persistent_world") == "oakhaven"
        assert english["language"] == "English"
        well = english["objects"]["TownWell"]["sprite_description"]

        switched = await client.post(f"/sessions/{sid}/language", json={"language": "Français"})
        assert switched.status_code == 200
        french = switched.json()
        assert french["language"] == "Français"
        assert french["player_instructions"].startswith("[Français] ")
        assert french["narrative"].startswith("[Français] ")
        assert french["sprite_view"]["TownWell"]["label"] == "[Français] TownWell"
        assert french["objects"]["TownWell"]["sprite_description"] == well

        saved = store.get_player("lang-tok")
        assert saved is not None
        assert saved["language"] == "Français"

        later = await client.get(f"/sessions/{sid}/state")
        assert later.status_code == 200
        assert later.json()["language"] == "Français"
        assert later.json()["sprite_view"]["TownWell"]["description"].startswith("[Français] ")


@pytest.mark.asyncio
async def test_persistent_non_english_start_batches_one_translation_call(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    monkeypatch.setenv("TRANSLATION_MOCK", "0")
    calls = []

    async def fake_batch(payload, language):
        calls.append(dict(payload))
        return {key: f"[{language}] {text}" for key, text in payload.items()}

    monkeypatch.setattr("core.api.language._llm_translate_batch", fake_batch)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/sessions",
            json={"player_token": "batch-lang-tok", "language": "Portuguese"},
        )
        assert created.status_code == 200
        sid = created.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "batch-lang-tok", "language": "Portuguese"},
        )
        assert started.status_code == 200
        body = started.json()
        assert body["language"] == "Portuguese"
        assert body["player_instructions"].startswith("[Portuguese] ")
        assert body["narrative"].startswith("[Portuguese] ")
        assert body["sprite_view"]["TownWell"]["label"] == "[Portuguese] TownWell"
        assert len(calls) == 1
        assert len(calls[0]) > 10

        later = await client.get(f"/sessions/{sid}/state")
        assert later.status_code == 200
        assert later.json()["sprite_view"]["TownWell"]["label"] == "[Portuguese] TownWell"
        assert len(calls) == 1


@pytest.mark.asyncio
async def test_join_link_into_persistent_world_lands_in_host_world_and_room(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/sessions",
            json={"player_token": "join-oak", "language": "English"},
        )
        assert created.status_code == 200
        sid = created.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "join-oak", "language": "English"},
        )
        assert started.status_code == 200
        assert started.json().get("persistent_world") == "oakhaven"
        joined = await client.post(f"/sessions/{sid}/join", json={"name": "Guest"})
        assert joined.status_code == 200, joined.text
        body = joined.json()
        assert body["session_id"] != sid
        assert body["name"] == "Guest"
        assert body["state"]["persistent_world"] == "oakhaven"
        assert body["state"]["level_name"] == started.json()["level_name"]
        names = sorted(m["name"] for m in body["state"]["members"])
        assert "Guest" in names and len(names) == 2

        standard = await client.post("/sessions")
        assert standard.status_code == 200
        standard_sid = standard.json()["session_id"]
        standard_started = await client.post(
            f"/sessions/{standard_sid}/start?use_mock=true&starting_level=01_treasure_dungeon"
        )
        assert standard_started.status_code == 200
        joined = await client.post(f"/sessions/{standard_sid}/join", json={"name": "Bo"})
        assert joined.status_code == 200, joined.text
        assert joined.json()["name"] == "Bo"
        assert joined.json()["state"]["multiplayer"] is True


def _player_bodies(objects: dict) -> list[str]:
    from core.domain.players import player_body_keys

    return player_body_keys(objects or {}, on_grid_only=False)


@pytest.mark.asyncio
async def test_persistent_command_tick_moves_room_and_persists(monkeypatch):
    """A real /command tick (not pw.move_player) must apply after_tick and SQLite."""
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()

    original = TurnOrchestrator._get_mock_turn_response

    def market_exit(self, player_input: str) -> str:
        text = original(self, player_input)
        return text.replace("treasure_dungeon_level_2", "oakhaven_market")

    monkeypatch.setattr(TurnOrchestrator, "_get_mock_turn_response", market_exit)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/sessions",
            json={"player_token": "tick-tok", "language": "English", "display_name": "Tick"},
        )
        assert created.status_code == 200
        sid = created.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "tick-tok", "language": "English", "display_name": "Tick"},
        )
        assert started.status_code == 200
        assert started.json()["level_name"] == "10_oakhaven_square"

        turned = await client.post(
            f"/sessions/{sid}/command?use_mock=true",
            json={"command": "walk to the west exit"},
        )
        assert turned.status_code == 200, turned.text
        body = turned.json()
        assert body["level_name"] == "oakhaven_market"
        assert pw.player_meta(sid)["room_id"] == "oakhaven_market"

        saved = store.get_player("tick-tok")
        assert saved is not None
        assert saved["current_room"] == "oakhaven_market"
        room = store.get_room("oakhaven", "oakhaven_market")
        assert room is not None
        square = store.get_room("oakhaven", "10_oakhaven_square")
        assert square is not None
        history = square.get("history") or []
        assert history, "the leaving room should record the turn in SQLite"


@pytest.mark.asyncio
async def test_persistent_snapshot_reload_strips_ghost_bodies(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/sessions", json={"player_token": "ghost-a", "display_name": "Ada"})
        sid = created.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "ghost-a", "display_name": "Ada"},
        )
        assert started.status_code == 200
        assert _player_bodies(started.json()["objects"])

        pw.reset_runtime()

        again = await client.post("/sessions", json={"player_token": "ghost-b", "display_name": "Bea"})
        sid2 = again.json()["session_id"]
        restarted = await client.post(
            f"/sessions/{sid2}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "ghost-b", "display_name": "Bea"},
        )
        assert restarted.status_code == 200
        bodies = _player_bodies(restarted.json()["objects"])
        assert len(bodies) == 1, bodies
        room = pw.room_entry_for(sid2)
        assert room is not None
        live_bodies = _player_bodies(room["session"].current_objects)
        assert live_bodies == bodies


@pytest.mark.asyncio
async def test_same_token_second_session_evicts_the_first(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post("/sessions", json={"player_token": "dup-tok", "display_name": "Dup"})
        sid1 = first.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid1}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "dup-tok", "display_name": "Dup"},
        )
        assert started.status_code == 200
        resume = started.json()["resume_code"]

        second = await client.post(
            "/sessions",
            json={"player_token": "dup-tok", "resume_code": resume, "display_name": "Dup"},
        )
        sid2 = second.json()["session_id"]
        resumed = await client.post(
            f"/sessions/{sid2}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "dup-tok", "resume_code": resume, "display_name": "Dup"},
        )
        assert resumed.status_code == 200
        bodies = _player_bodies(resumed.json()["objects"])
        assert len(bodies) == 1, bodies
        assert pw.player_meta(sid1) is None
        assert pw.player_meta(sid2) is not None
        gone = await client.get(f"/sessions/{sid1}/state")
        assert gone.status_code == 404


@pytest.mark.asyncio
async def test_expired_persistent_session_leaves_room_and_keeps_shared_llm(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    monkeypatch.setenv("SESSION_TTL_SECONDS", "1")
    import core.main as main_module

    closed = {"n": 0}

    class FakeLLM:
        async def close(self):
            closed["n"] += 1

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        a = await client.post("/sessions", json={"player_token": "ttl-a", "display_name": "Ann"})
        b = await client.post("/sessions", json={"player_token": "ttl-b", "display_name": "Ben"})
        sid_a, sid_b = a.json()["session_id"], b.json()["session_id"]
        assert (await client.post(
            f"/sessions/{sid_a}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "ttl-a", "display_name": "Ann"},
        )).status_code == 200
        started_b = await client.post(
            f"/sessions/{sid_b}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "ttl-b", "display_name": "Ben"},
        )
        assert started_b.status_code == 200
        room = pw.room_entry_for(sid_b)
        assert room is not None
        room["orchestrator"].llm_client = FakeLLM()
        main_module._sessions[sid_a]["orchestrator"] = room["orchestrator"]
        main_module._sessions[sid_a]["last_activity"] = 0
        main_module._sessions[sid_b]["last_activity"] = 10**12

        expired = await main_module._cleanup_inactive_sessions_once()
        assert expired >= 1
        assert sid_a not in main_module._sessions
        assert pw.player_meta(sid_a) is None
        assert sid_b in pw.occupants(pw.player_meta(sid_b)["room_session_id"])
        live = pw.room_entry_for(sid_b)
        assert live is not None
        bodies = _player_bodies(live["session"].current_objects)
        controllers = [
            str((live["session"].current_objects.get(body) or {}).get("state", ""))
            for body in bodies
        ]
        assert any("Ben" in text for text in controllers)
        assert any("Ann" in text for text in controllers)
        notes = [n.get("text", "") for n in (live.get("open_notes") or [])]
        notes.extend(live["session"].prompt_notes or [])
        assert any("Ann has left" in str(text) for text in notes)
        assert closed["n"] == 0
        still = await client.get(f"/sessions/{sid_b}/state")
        assert still.status_code == 200


@pytest.mark.asyncio
async def test_persistent_occupants_are_listed_for_broadcast(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        a = await client.post("/sessions", json={"player_token": "ws-a", "display_name": "Ann"})
        b = await client.post("/sessions", json={"player_token": "ws-b", "display_name": "Ben"})
        sid_a, sid_b = a.json()["session_id"], b.json()["session_id"]
        assert (await client.post(
            f"/sessions/{sid_a}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "ws-a", "display_name": "Ann"},
        )).status_code == 200
        assert (await client.post(
            f"/sessions/{sid_b}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "ws-b", "display_name": "Ben"},
        )).status_code == 200
        occupants = set(main_module._persistent_occupant_sessions(sid_a))
        assert sid_a in occupants and sid_b in occupants


def _remove_notes(entry: dict) -> list[str]:
    notes = list(entry.get("orchestrator").session.prompt_notes or [])
    notes.extend(n.get("text", "") for n in entry.get("open_notes") or [])
    return [text for text in notes if str(text).startswith("Remove ") and "no player controls it any more" in str(text)]


@pytest.mark.asyncio
async def test_renamed_co_occupant_body_is_not_flagged_for_deletion(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        a = await client.post("/sessions", json={"player_token": "note-a", "display_name": "Ada"})
        b = await client.post("/sessions", json={"player_token": "note-b", "display_name": "Bea"})
        sid_a, sid_b = a.json()["session_id"], b.json()["session_id"]
        started_a = await client.post(
            f"/sessions/{sid_a}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "note-a", "display_name": "Ada"},
        )
        started_b = await client.post(
            f"/sessions/{sid_b}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "note-b", "display_name": "Bea"},
        )
        assert started_a.status_code == 200 and started_b.status_code == 200
        renamed = await client.post(f"/sessions/{sid_a}/name", json={"name": "Mira"})
        assert renamed.status_code == 200, renamed.text

        entry_b = main_module._sessions[sid_b]
        main_module._after_tick_notes(entry_b)
        assert _remove_notes(entry_b) == []
        room = pw.room_entry_for(sid_b)
        assert room is not None
        bodies = _player_bodies(room["session"].current_objects)
        assert len(bodies) == 2, bodies


@pytest.mark.asyncio
async def test_room_world_version_advances_for_idle_co_occupant(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        a = await client.post("/sessions", json={"player_token": "ver-a", "display_name": "Ann"})
        sid_a = a.json()["session_id"]
        started_a = await client.post(
            f"/sessions/{sid_a}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "ver-a", "display_name": "Ann"},
        )
        assert started_a.status_code == 200
        version_alone = started_a.json()["world_version"]

        b = await client.post("/sessions", json={"player_token": "ver-b", "display_name": "Ben"})
        sid_b = b.json()["session_id"]
        started_b = await client.post(
            f"/sessions/{sid_b}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "ver-b", "display_name": "Ben"},
        )
        assert started_b.status_code == 200
        idle_after_join = (await client.get(f"/sessions/{sid_a}/state")).json()
        assert idle_after_join["world_version"] > version_alone
        assert started_b.json()["world_version"] == idle_after_join["world_version"]

        queued = await client.post(
            f"/sessions/{sid_b}/command?use_mock=true",
            json={"command": "look around"},
        )
        assert queued.status_code == 200, queued.text
        turned = await client.post(
            f"/sessions/{sid_a}/command?use_mock=true",
            json={"command": "wait"},
        )
        assert turned.status_code == 200, turned.text
        idle_after_turn = (await client.get(f"/sessions/{sid_a}/state")).json()
        assert idle_after_turn["world_version"] > idle_after_join["world_version"]
        assert turned.json()["world_version"] == idle_after_turn["world_version"]

        closed = await client.post(f"/sessions/{sid_b}/close")
        assert closed.status_code == 200
        idle_after_leave = (await client.get(f"/sessions/{sid_a}/state")).json()
        assert idle_after_leave["world_version"] > idle_after_turn["world_version"]


@pytest.mark.asyncio
async def test_saved_display_name_and_same_name_bodies_survive_reload(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/sessions", json={"player_token": "name-tok"})
        sid = created.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "name-tok", "display_name": "Mira"},
        )
        assert started.status_code == 200
        assert store.get_player("name-tok")["display_name"] == "Mira"

        reload = await client.post("/sessions", json={"player_token": "name-tok"})
        sid2 = reload.json()["session_id"]
        resumed = await client.post(
            f"/sessions/{sid2}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "name-tok"},
        )
        assert resumed.status_code == 200
        assert store.get_player("name-tok")["display_name"] == "Mira"
        members = main_module._sessions[sid2]["members"]
        assert members[0]["name"] == "Mira"

        twin_a = await client.post("/sessions", json={"player_token": "twin-a", "display_name": "Twin"})
        twin_b = await client.post("/sessions", json={"player_token": "twin-b", "display_name": "Twin"})
        sid_ta, sid_tb = twin_a.json()["session_id"], twin_b.json()["session_id"]
        assert (await client.post(
            f"/sessions/{sid_ta}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "twin-a", "display_name": "Twin"},
        )).status_code == 200
        started_tb = await client.post(
            f"/sessions/{sid_tb}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "twin-b", "display_name": "Twin"},
        )
        assert started_tb.status_code == 409
        assert "already taken" in str(started_tb.json().get("detail") or "")
        started_tb = await client.post(
            f"/sessions/{sid_tb}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "twin-b", "display_name": "Twin B"},
        )
        assert started_tb.status_code == 200
        body_a = main_module._sessions[sid_ta]["members"][0]["body"]
        body_b = main_module._sessions[sid_tb]["members"][0]["body"]
        assert body_a and body_b and body_a != body_b
        main_module._mp_claim_bodies(main_module._sessions[sid_ta])
        main_module._mp_claim_bodies(main_module._sessions[sid_tb])
        main_module._after_tick_notes(main_module._sessions[sid_ta])
        main_module._after_tick_notes(main_module._sessions[sid_tb])
        assert main_module._sessions[sid_ta]["members"][0]["body"] == body_a
        assert main_module._sessions[sid_tb]["members"][0]["body"] == body_b
        room = pw.room_entry_for(sid_ta)
        assert body_a in room["session"].current_objects
        assert body_b in room["session"].current_objects


@pytest.mark.asyncio
async def test_invalid_resume_code_returns_404_without_falling_back(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/sessions", json={"player_token": "keep-tok", "display_name": "Keep"})
        sid = created.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "keep-tok", "display_name": "Keep"},
        )
        assert started.status_code == 200
        resume = started.json()["resume_code"]
        assert resume

        other = await client.post(
            "/sessions",
            json={"player_token": "keep-tok", "resume_code": "OAK-NOPE", "display_name": "Keep"},
        )
        sid2 = other.json()["session_id"]
        missing = await client.post(
            f"/sessions/{sid2}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "keep-tok", "resume_code": "OAK-NOPE", "display_name": "Keep"},
        )
        assert missing.status_code == 404
        assert missing.json()["detail"] == "Resume code not found"
        saved = store.get_player("keep-tok")
        assert saved is not None
        assert saved["resume_code"] == resume
        assert saved["display_name"] == "Keep"
        still = await client.get(f"/sessions/{sid}/state")
        assert still.status_code == 200
        assert still.json()["resume_code"] == resume


def _body_tiles(grid: list, body: str) -> list[tuple[int, int]]:
    tiles = []
    for y, row in enumerate(grid or []):
        if not isinstance(row, list):
            continue
        for x, cell in enumerate(row):
            names = [part.strip() for part in str(cell).split(";") if part.strip()]
            if body in names:
                tiles.append((y, x))
    return tiles


@pytest.mark.asyncio
async def test_two_fresh_browsers_keep_distinct_bodies_names_and_tiles(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        a = await client.post("/sessions", json={"player_token": "fresh-a", "language": "English"})
        b = await client.post("/sessions", json={"player_token": "fresh-b", "language": "English"})
        sid_a, sid_b = a.json()["session_id"], b.json()["session_id"]
        started_a = await client.post(
            f"/sessions/{sid_a}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "fresh-a", "language": "English"},
        )
        started_b = await client.post(
            f"/sessions/{sid_b}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "fresh-b", "language": "English"},
        )
        assert started_a.status_code == 200, started_a.text
        assert started_b.status_code == 200, started_b.text

        room = pw.room_entry_for(sid_a)
        assert room is pw.room_entry_for(sid_b)
        objects = room["session"].current_objects
        assert "Player_1" in objects
        assert "Player_2" in objects
        state_a = str(objects["Player_1"].get("state", ""))
        state_b = str(objects["Player_2"].get("state", ""))
        assert "ControlledBy: Player 1" in state_a
        assert "ControlledBy: Player 2" in state_b
        tiles_a = _body_tiles(room["session"].current_grid, "Player_1")
        tiles_b = _body_tiles(room["session"].current_grid, "Player_2")
        assert len(tiles_a) == 1 and len(tiles_b) == 1
        assert tiles_a[0] != tiles_b[0]

        still_a = await client.get(f"/sessions/{sid_a}/state")
        still_b = await client.get(f"/sessions/{sid_b}/state")
        assert still_a.status_code == 200 and still_b.status_code == 200
        assert "Player_1" in still_a.json()["objects"]
        assert "Player_2" in still_a.json()["objects"]
        members_a = main_module._sessions[sid_a]["members"]
        members_b = main_module._sessions[sid_b]["members"]
        assert members_a[0]["name"] == "Player 1"
        assert members_b[0]["name"] == "Player 2"
        assert members_a[0]["body"] == "Player_1"
        assert members_b[0]["body"] == "Player_2"


@pytest.mark.asyncio
async def test_world_version_stays_monotonic_across_restart(monkeypatch, tmp_path):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module
    from core.api.session_store import SessionStore

    store = SessionStore(tmp_path / "sessions")
    monkeypatch.setattr(main_module, "_session_store", store)

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post(
            "/sessions",
            json={"player_token": "restart-tok", "language": "English"},
        )
        sid = created.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "restart-tok", "language": "English"},
        )
        assert started.status_code == 200, started.text
        before = int(started.json()["world_version"])
        saved_entry_version = int(main_module._sessions[sid].get("world_version", 0) or 0)
        assert before >= saved_entry_version

        pw.reset_runtime()
        main_module._sessions.clear()
        main_module._turn_locks.clear()

        restored = await client.get(f"/sessions/{sid}/state")
        assert restored.status_code == 200, restored.text
        after = int(restored.json()["world_version"])
        assert after > before
        assert after > saved_entry_version
        assert pw.world_version() >= after
        room = pw.room_entry_for(sid)
        assert room is not None
        assert "Player_1" in room["session"].current_objects


@pytest.mark.asyncio
async def test_persistent_room_suggestions_per_occupant_and_translated(monkeypatch):
    """Each persistent occupant gets their own Next Actions hint, including a lone unprefixed line."""
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    monkeypatch.setenv("TRANSLATION_MOCK", "0")
    calls = []

    async def fake_batch(payload, language):
        calls.append(dict(payload))
        return {key: f"[{language}] {text}" for key, text in payload.items()}

    monkeypatch.setattr("core.api.language._llm_translate_batch", fake_batch)
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        a = await client.post("/sessions", json={"player_token": "sug-a", "display_name": "Ann", "language": "English"})
        b = await client.post(
            "/sessions",
            json={"player_token": "sug-b", "display_name": "Bea", "language": "Portuguese"},
        )
        sid_a, sid_b = a.json()["session_id"], b.json()["session_id"]
        assert (await client.post(
            f"/sessions/{sid_a}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "sug-a", "display_name": "Ann", "language": "English"},
        )).status_code == 200
        started_b = await client.post(
            f"/sessions/{sid_b}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "sug-b", "display_name": "Bea", "language": "Portuguese"},
        )
        assert started_b.status_code == 200
        calls.clear()

        room = pw.room_entry_for(sid_a)
        assert room is not None
        room["chain_pending"] = "Ann: talk to Mara\nBea: look at the well"
        room["chain_tick"] = 1
        room["last_reaction_window_ms"] = 30000
        state_a = (await client.get(f"/sessions/{sid_a}/state")).json()
        state_b = (await client.get(f"/sessions/{sid_b}/state")).json()
        assert state_a["multiplayer"] is True
        assert len(main_module._sessions[sid_a]["members"]) == 1
        assert state_a["suggestion"] == "talk to Mara"
        assert state_a["pending_actions"] == "Ann: talk to Mara\nBea: look at the well"
        assert state_b["suggestion"] == "[Portuguese] look at the well"
        assert state_b["pending_actions"] == "[Portuguese] Ann: talk to Mara\nBea: look at the well"
        assert len(calls) == 1
        assert any(text == "look at the well" for text in calls[0].values())
        assert any(text == "Ann: talk to Mara\nBea: look at the well" for text in calls[0].values())

        room["chain_pending"] = "Bea: look at the well"
        leaked = (await client.get(f"/sessions/{sid_a}/state")).json()
        assert leaked["suggestion"] == ""

        closed = await client.post(f"/sessions/{sid_b}/close")
        assert closed.status_code == 200
        room = pw.room_entry_for(sid_a)
        assert room is not None
        room["chain_pending"] = "walk to the well and wait"
        room["chain_tick"] = 1
        alone = (await client.get(f"/sessions/{sid_a}/state")).json()
        assert alone["suggestion"] == "walk to the well and wait"

        original = TurnOrchestrator._get_mock_turn_response

        def with_next_actions(self, player_input: str) -> str:
            text = original(self, player_input)
            return text.replace(
                "</response>",
                "### Next Actions\nAnn: keep talking to Mara\n\n### Reaction Window\n30\n</response>",
            )

        monkeypatch.setattr(TurnOrchestrator, "_get_mock_turn_response", with_next_actions)
        turned = await client.post(
            f"/sessions/{sid_a}/command?use_mock=true",
            json={"command": "look around"},
        )
        assert turned.status_code == 200, turned.text
        assert turned.json()["suggestion"] == "keep talking to Mara"
        later = (await client.get(f"/sessions/{sid_a}/state")).json()
        assert later["pending_actions"] == "Ann: keep talking to Mara"
        assert later["suggestion"] == "keep talking to Mara"


async def _ok_moderation(behaviors):
    from core.api.behaviors_moderation import ModerationResult

    return ModerationResult(approved=True, reason="")


async def _start_pair(client, token_a, name_a, token_b, name_b):
    a = await client.post("/sessions", json={"player_token": token_a, "display_name": name_a})
    b = await client.post("/sessions", json={"player_token": token_b, "display_name": name_b})
    sid_a, sid_b = a.json()["session_id"], b.json()["session_id"]
    started_a = await client.post(
        f"/sessions/{sid_a}/start?use_mock=true&starting_level=10_oakhaven_square",
        json={"player_token": token_a, "display_name": name_a},
    )
    started_b = await client.post(
        f"/sessions/{sid_b}/start?use_mock=true&starting_level=10_oakhaven_square",
        json={"player_token": token_b, "display_name": name_b},
    )
    assert started_a.status_code == 200, started_a.text
    assert started_b.status_code == 200, started_b.text
    return sid_a, sid_b, a.json()["member_id"], b.json()["member_id"]


@pytest.mark.asyncio
async def test_closed_tab_ws_leave_removes_ghost_body_and_notifies(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    monkeypatch.setattr(main_module, "WS_LEAVE_GRACE_SEC", 0.0)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid_a, sid_b, mid_a, mid_b = await _start_pair(client, "leave-a", "Ann", "leave-b", "Ben")
        room = pw.room_entry_for(sid_a)
        assert room is not None
        body_b = main_module._sessions[sid_b]["members"][0]["body"]
        assert body_b in room["session"].current_objects
        main_module._client_seen.setdefault(sid_b, {})
        main_module._client_seen[sid_b][mid_b] = 0.0
        main_module._client_seen[sid_b]["host"] = 0.0
        main_module._schedule_ws_leave(sid_b, mid_b)
        await asyncio.sleep(0.05)
        assert pw.player_meta(sid_b) is None
        assert sid_b not in pw.occupants(pw.player_meta(sid_a)["room_session_id"])
        live = pw.room_entry_for(sid_a)
        assert live is not None
        assert body_b in live["session"].current_objects
        notes = [n.get("text", "") for n in live.get("open_notes") or []]
        notes.extend(live["session"].prompt_notes or [])
        assert any("Ben has left" in str(text) for text in notes)
        remaining = (await client.get(f"/sessions/{sid_a}/state")).json()
        assert remaining["members"]
        assert all(m["name"] != "Ben" for m in remaining["members"])
        assert sid_a in pw.occupants(pw.player_meta(sid_a)["room_session_id"])


@pytest.mark.asyncio
async def test_two_occupants_merge_on_room_pending_and_share_clock(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid_a, sid_b, _, _ = await _start_pair(client, "merge-a", "Ann", "merge-b", "Ben")
        room = pw.room_entry_for(sid_a)
        assert room is pw.room_entry_for(sid_b)
        room_sid = pw.player_meta(sid_a)["room_session_id"]
        seq_before = int(room.get("mp_seq", 0) or 0)
        version_before = (await client.get(f"/sessions/{sid_a}/state")).json()["world_version"]

        first = await client.post(
            f"/sessions/{sid_a}/command?use_mock=true",
            json={"command": "look around"},
        )
        assert first.status_code == 200, first.text
        assert first.json().get("queued") is True
        assert room.get("mp_pending")
        state_a = (await client.get(f"/sessions/{sid_a}/state")).json()
        state_b = (await client.get(f"/sessions/{sid_b}/state")).json()
        assert state_a["tick_deadline_ms"] > 0
        assert state_a["tick_deadline_ms"] == state_b["tick_deadline_ms"]
        assert room_sid in main_module._mp_deadlines
        timers = [key for key in main_module._mp_timers if key == room_sid]
        assert len(timers) == 1

        second = await client.post(
            f"/sessions/{sid_b}/command?use_mock=true",
            json={"command": "wait"},
        )
        assert second.status_code == 200, second.text
        assert not second.json().get("queued")
        assert not room.get("mp_pending")
        assert int(room.get("mp_seq", 0) or 0) == seq_before + 1
        after_a = (await client.get(f"/sessions/{sid_a}/state")).json()
        after_b = (await client.get(f"/sessions/{sid_b}/state")).json()
        assert after_a["world_version"] > version_before
        assert after_a["world_version"] == after_b["world_version"]
        assert after_a["turn_number"] == after_b["turn_number"]


@pytest.mark.asyncio
async def test_room_members_rename_and_party_include_every_occupant(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid_a, sid_b, _, _ = await _start_pair(client, "party-a", "Ann", "party-b", "Ben")
        state_a = (await client.get(f"/sessions/{sid_a}/state")).json()
        names = sorted(m["name"] for m in state_a["members"])
        assert names == ["Ann", "Ben"]
        room = pw.room_entry_for(sid_a)
        section = room["session"].multiplayer_section or ""
        assert "2 players" in section

        taken = await client.post(f"/sessions/{sid_a}/name", json={"name": "Ben"})
        assert taken.status_code == 409

        renamed = await client.post(f"/sessions/{sid_a}/name", json={"name": "Mira"})
        assert renamed.status_code == 200, renamed.text
        assert sorted(m["name"] for m in renamed.json()["members"]) == ["Ben", "Mira"]
        notes = room.get("open_notes") or []
        assert any(n.get("kind") == "rename" and n.get("name") == "Mira" for n in notes)
        idle_b = (await client.get(f"/sessions/{sid_b}/state")).json()
        assert sorted(m["name"] for m in idle_b["members"]) == ["Ben", "Mira"]
        main_module._mp_adopt_renames(main_module._sessions[sid_b])


@pytest.mark.asyncio
async def test_persistent_death_ends_only_the_dead_body(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid_a, sid_b, _, _ = await _start_pair(client, "die-a", "Ann", "die-b", "Ben")
        room = pw.room_entry_for(sid_a)
        body_b = main_module._sessions[sid_b]["members"][0]["body"]
        original = TurnOrchestrator._get_mock_turn_response

        def kill_ben(self, player_input: str) -> str:
            text = original(self, player_input)
            return text.replace(
                "</response>",
                "### Optional Object Updates\n"
                "{\n"
                f'  "{body_b}": {{\n'
                '    "z_index": 500,\n'
                '    "in_grid": true,\n'
                '    "state": "Dead traveler (health 0/20); RigidBody; ControlledBy: Ben",\n'
                '    "sprite_description": "fallen traveler"\n'
                "  }\n"
                "}\n\n"
                "### Ending Status\n"
                "{\n"
                '  "HasEnded": false,\n'
                '  "HasWon": false,\n'
                '  "HasLost": false,\n'
                f'  "EndedPlayers": ["{body_b}"],\n'
                '  "Transitions": []\n'
                "}\n"
                "</response>",
            )

        monkeypatch.setattr(TurnOrchestrator, "_get_mock_turn_response", kill_ben)
        first = await client.post(
            f"/sessions/{sid_a}/command?use_mock=true",
            json={"command": "strike Ben"},
        )
        assert first.status_code == 200, first.text
        second = await client.post(
            f"/sessions/{sid_b}/command?use_mock=true",
            json={"command": "wait"},
        )
        assert second.status_code == 200, second.text
        assert main_module._sessions[sid_b].get("run_ended") is True
        assert not main_module._sessions[sid_a].get("run_ended")
        living = (await client.get(f"/sessions/{sid_a}/state")).json()
        dead = (await client.get(f"/sessions/{sid_b}/state")).json()
        assert living["has_ended"] is False
        assert dead["has_ended"] is True
        assert pw.room_entry_for(sid_a) is not None
        assert sid_a in pw.occupants(pw.player_meta(sid_a)["room_session_id"])
        later = await client.post(
            f"/sessions/{sid_a}/command?use_mock=true",
            json={"command": "look around"},
        )
        assert later.status_code == 200, later.text
        assert later.json()["has_ended"] is False
        assert not later.json().get("queued")


@pytest.mark.asyncio
async def test_persistent_permadeath_resets_character_and_restarts_in_entry(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid_a, sid_b, _, _ = await _start_pair(client, "permadeath-a", "Ann", "permadeath-b", "Ben")
        token_b = "permadeath-b"
        saved_before = store.get_player(token_b)
        assert saved_before is not None
        resume_b = saved_before["resume_code"]
        body_b = main_module._sessions[sid_b]["members"][0]["body"]
        inv_b = main_module._sessions[sid_b]["members"][0]["inventory"]
        room = pw.room_entry_for(sid_b)
        room["session"].current_objects[inv_b]["state"] = '["looted relic", "2 gold"]'
        room["session"].current_states[inv_b] = '["looted relic", "2 gold"]'
        room["session"].current_objects[body_b]["state"] = (
            "Hurt traveler (health 4/20); RigidBody; ControlledBy: Ben"
        )
        pw.save_player_from_room(sid_b, main_module._sessions[sid_b], store=store)

        original = TurnOrchestrator._get_mock_turn_response

        def kill_ben(self, player_input: str) -> str:
            text = original(self, player_input)
            return text.replace(
                "</response>",
                "### Optional Object Updates\n"
                "{\n"
                f'  "{body_b}": {{\n'
                '    "z_index": 500,\n'
                '    "in_grid": true,\n'
                '    "state": "Dead traveler (health 0/20); RigidBody; ControlledBy: Ben",\n'
                '    "sprite_description": "fallen traveler"\n'
                "  }\n"
                "}\n\n"
                "### Ending Status\n"
                "{\n"
                '  "HasEnded": false,\n'
                '  "HasWon": false,\n'
                '  "HasLost": false,\n'
                f'  "EndedPlayers": ["{body_b}"],\n'
                '  "Transitions": []\n'
                "}\n"
                "</response>",
            )

        monkeypatch.setattr(TurnOrchestrator, "_get_mock_turn_response", kill_ben)
        first = await client.post(
            f"/sessions/{sid_a}/command?use_mock=true",
            json={"command": "strike Ben"},
        )
        assert first.status_code == 200, first.text
        second = await client.post(
            f"/sessions/{sid_b}/command?use_mock=true",
            json={"command": "wait"},
        )
        assert second.status_code == 200, second.text
        dead_state = (await client.get(f"/sessions/{sid_b}/state")).json()
        assert dead_state["has_ended"] is True
        assert dead_state["has_lost"] is True

        reset = store.get_player(token_b)
        assert reset is not None
        assert reset["resume_code"] == resume_b
        assert reset["world_id"] == "oakhaven"
        assert reset["display_name"] == "Ben"
        assert reset.get("current_room") == "10_oakhaven_square"
        assert not (reset.get("body_state") or "")
        assert reset.get("inventory") in (None, [])
        assert "Dead traveler" not in str(reset.get("body_state") or "")
        assert "looted relic" not in str(reset.get("inventory") or "")

        closed = await client.post(f"/sessions/{sid_b}/close")
        assert closed.status_code in (200, 204, 404)

        restart = await client.post("/sessions", json={"player_token": token_b, "display_name": "Ben"})
        sid_new = restart.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid_new}/start?use_mock=true&starting_level=oakhaven_forest_ruins",
            json={"player_token": token_b, "resume_code": resume_b, "display_name": "Ben"},
        )
        assert started.status_code == 200, started.text
        fresh = started.json()
        assert fresh["level_name"] == "10_oakhaven_square"
        assert fresh.get("has_ended") is False
        objects = fresh.get("objects") or {}
        fresh_body = main_module._sessions[sid_new]["members"][0]["body"]
        fresh_inv = main_module._sessions[sid_new]["members"][0]["inventory"]
        body_state = str((objects.get(fresh_body) or {}).get("state") or "")
        inv_state = str((objects.get(fresh_inv) or {}).get("state") or "")
        assert "health 20/20" in body_state
        assert "Dead traveler" not in body_state
        assert "worn dagger" in inv_state
        assert "15 gold" in inv_state
        assert "looted relic" not in inv_state
        restored = store.get_player(token_b)
        assert restored["resume_code"] == resume_b
        assert restored["current_room"] == "10_oakhaven_square"


@pytest.mark.asyncio
async def test_persistent_permadeath_keeps_world_shard_isolation(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid = (await client.post(
            "/sessions", json={"player_token": "shard-die", "display_name": "Mira", "world": "a"},
        )).json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "shard-die", "display_name": "Mira", "world": "a"},
        )
        assert started.status_code == 200, started.text
        body = main_module._sessions[sid]["members"][0]["body"]
        original = TurnOrchestrator._get_mock_turn_response

        def kill_mira(self, player_input: str) -> str:
            text = original(self, player_input)
            return text.replace(
                "</response>",
                "### Ending Status\n"
                "{\n"
                '  "HasEnded": true,\n'
                '  "HasWon": false,\n'
                '  "HasLost": true,\n'
                f'  "EndedPlayers": ["{body}"],\n'
                '  "Transitions": []\n'
                "}\n"
                "</response>",
            )

        monkeypatch.setattr(TurnOrchestrator, "_get_mock_turn_response", kill_mira)
        tick = await client.post(
            f"/sessions/{sid}/command?use_mock=true",
            json={"command": "wait"},
        )
        assert tick.status_code == 200, tick.text
        reset = store.get_player("shard-die")
        assert reset is not None
        assert reset["world_id"] == "oakhaven__a"
        assert reset.get("current_room") == "10_oakhaven_square"

        other = await client.post(
            "/sessions", json={"player_token": "shard-die", "display_name": "Mira", "world": "b"},
        )
        sid_b = other.json()["session_id"]
        start_b = await client.post(
            f"/sessions/{sid_b}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "shard-die", "display_name": "Mira", "world": "b"},
        )
        assert start_b.status_code == 200, start_b.text
        assert start_b.json().get("persistent_world") == "oakhaven__b"
        shard_a = store.get_player("shard-die")
        # Token from shard A must not restore into shard B; B is a new character.
        assert start_b.json()["level_name"] == "10_oakhaven_square"
        players_a = store.list_players("oakhaven__a")
        players_b = store.list_players("oakhaven__b")
        assert any(p["display_name"] == "Mira" for p in players_a)
        assert any(p["display_name"] == "Mira" for p in players_b)


@pytest.mark.asyncio
async def test_live_scene_edit_locks_room_and_protects_co_occupant_bodies(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid_a, sid_b, mid_a, _ = await _start_pair(client, "edit-a", "Ann", "edit-b", "Ben")
        room = pw.room_entry_for(sid_a)
        body_a = main_module._sessions[sid_a]["members"][0]["body"]
        body_b = main_module._sessions[sid_b]["members"][0]["body"]
        before_b = copy.deepcopy(room["session"].current_objects[body_b])
        version_before = int(room.get("edit_version", 0) or 0)
        snap = (await client.get(
            f"/sessions/{sid_a}/level-snapshot",
            headers={"X-Member-Id": mid_a},
        )).json()
        name = next(
            k for k, v in snap["Objects"].items()
            if k not in (body_a, body_b) and isinstance(v, dict) and "state" in v
        )
        body = {**copy.deepcopy(snap), "mode": "live"}
        body["Objects"][name]["state"] = "edited live"
        applied = await client.post(
            f"/sessions/{sid_a}/level/apply",
            json=body,
            headers={"X-Member-Id": mid_a},
        )
        assert applied.status_code == 200, applied.text
        assert applied.json()["mode"] == "live"
        assert int(room.get("edit_version", 0) or 0) == version_before + 1
        assert body_a in room["session"].current_objects
        assert body_b in room["session"].current_objects
        assert room["session"].current_objects[body_b]["state"] == before_b["state"]
        idle_b = (await client.get(f"/sessions/{sid_b}/state")).json()
        assert idle_b["edit_version"] == version_before + 1
        assert idle_b["objects"][name]["state"] == "edited live"


@pytest.mark.asyncio
async def test_rename_then_join_does_not_give_two_players_the_same_body(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        a = await client.post("/sessions", json={"player_token": "race-a", "display_name": "Player 1"})
        sid_a = a.json()["session_id"]
        started_a = await client.post(
            f"/sessions/{sid_a}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "race-a", "display_name": "Player 1"},
        )
        assert started_a.status_code == 200, started_a.text
        renamed = await client.post(f"/sessions/{sid_a}/name", json={"name": "Player 001"})
        assert renamed.status_code == 200, renamed.text
        pending = main_module._sessions[sid_a]["members"][0].get("rename") or {}
        assert pending.get("body") == "Player_001"

        blocked = await client.post("/sessions", json={"player_token": "race-b", "display_name": "Player 001"})
        blocked_sid = blocked.json()["session_id"]
        blocked_start = await client.post(
            f"/sessions/{blocked_sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "race-b", "display_name": "Player 001"},
        )
        assert blocked_start.status_code == 409
        assert "already taken" in str(blocked_start.json().get("detail") or "")

        b = await client.post("/sessions", json={"player_token": "race-b", "display_name": "Player 003"})
        sid_b = b.json()["session_id"]
        started_b = await client.post(
            f"/sessions/{sid_b}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "race-b", "display_name": "Player 003"},
        )
        assert started_b.status_code == 200, started_b.text
        body_a = main_module._sessions[sid_a]["members"][0]["body"]
        body_b = main_module._sessions[sid_b]["members"][0]["body"]
        assert body_a != body_b
        assert body_b != "Player_001"
        room = pw.room_entry_for(sid_a)
        assert body_b in room["session"].current_objects

        await client.post(f"/sessions/{sid_a}/command?use_mock=true", json={"command": "wait"})
        ticked = await client.post(f"/sessions/{sid_b}/command?use_mock=true", json={"command": "wait"})
        assert ticked.status_code == 200, ticked.text
        members = main_module._all_room_members(main_module._sessions[sid_a], sid_a)
        tracked = [m["body"] for m in members]
        assert len(set(tracked)) == 2, tracked
        inventories = [m["inventory"] for m in members]
        assert len(set(inventories)) == 2, inventories
        section = room["session"].multiplayer_section or ""
        assert f"controls {tracked[0]}" in section and f"controls {tracked[1]}" in section

        renamed_again = await client.post(f"/sessions/{sid_a}/name", json={"name": "Player 002"})
        assert renamed_again.status_code == 200, renamed_again.text
        names = sorted(m["name"] for m in renamed_again.json()["members"])
        assert names == ["Player 002", "Player 003"]
        bodies = [m["body"] for m in main_module._all_room_members(main_module._sessions[sid_a], sid_a)]
        assert len(set(bodies)) == 2, bodies


@pytest.mark.asyncio
async def test_back_to_back_persistent_renames_reserve_distinct_bodies(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid_a, sid_b, _, _ = await _start_pair(client, "ren-a", "Ann", "ren-b", "Ben")
        first = await client.post(f"/sessions/{sid_a}/name", json={"name": "Player 001"})
        second = await client.post(f"/sessions/{sid_b}/name", json={"name": "Player_001"})
        assert first.status_code == 200 and second.status_code == 200
        pending = [
            (main_module._sessions[sid_a]["members"][0].get("rename") or {}).get("body"),
            (main_module._sessions[sid_b]["members"][0].get("rename") or {}).get("body"),
        ]
        assert pending[0] and pending[1] and pending[0] != pending[1]
        room = pw.room_entry_for(sid_a)
        note_bodies = [n.get("body") for n in room.get("open_notes") or [] if n.get("kind") == "rename"]
        assert len(note_bodies) == 2 and note_bodies[0] != note_bodies[1]


@pytest.mark.asyncio
async def test_persistent_rename_stays_pending_across_a_tick_that_did_not_rename(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    import core.main as main_module

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid_a, sid_b, _, _ = await _start_pair(client, "pend-a", "Ada", "pend-b", "Bea")
        renamed = await client.post(f"/sessions/{sid_a}/name", json={"name": "Mira"})
        assert renamed.status_code == 200, renamed.text
        member = main_module._sessions[sid_a]["members"][0]
        assert member.get("rename", {}).get("body") == "Mira"
        await client.post(f"/sessions/{sid_a}/command?use_mock=true", json={"command": "wait"})
        await client.post(f"/sessions/{sid_b}/command?use_mock=true", json={"command": "wait"})
        assert member.get("rename", {}).get("body") == "Mira"
        room = pw.room_entry_for(sid_a)
        room["session"].current_objects["Mira"] = {
            "state": "traveler; ControlledBy: Mira", "in_grid": True, "z_index": 500,
        }
        room["session"].current_objects["Mira_Inventory"] = {
            "state": "[]", "in_grid": False, "z_index": 0,
        }
        main_module._mp_adopt_renames(main_module._sessions[sid_a])
        assert member["body"] == "Mira" and member["inventory"] == "Mira_Inventory"


def test_new_persistent_character_gets_entrypoint_starter_inventory():
    repo = LevelRepository("levels")
    store = get_world_store()
    identity = pw.resolve_identity(player_token="kit-tok", display_name="Kit", world_id="oakhaven", store=store)
    assert identity.get("inventory") is None
    entry = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "k", "name": "Kit", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="kit",
        player_entry=entry,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=identity,
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    inv_key = entry["members"][0]["inventory"]
    inv = pw.room_entry_for("kit")["session"].current_objects[inv_key]["state"]
    assert "15 gold" in inv and "worn dagger" in inv
    saved = store.get_player("kit-tok")
    assert saved is not None
    assert "15 gold" in str(saved.get("inventory"))


def test_returning_empty_inventory_is_not_refilled():
    repo = LevelRepository("levels")
    store = get_world_store()
    identity = pw.resolve_identity(player_token="broke-tok", display_name="Broke", world_id="oakhaven", store=store)
    identity["inventory"] = []
    identity["body_state"] = "Healthy traveler (health 20/20); RigidBody"
    store.save_player(identity)
    entry = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "b", "name": "Broke", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="broke",
        player_entry=entry,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=store.get_player("broke-tok"),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    inv_key = entry["members"][0]["inventory"]
    inv = pw.room_entry_for("broke")["session"].current_objects[inv_key]["state"]
    assert inv == "[]"
    saved = store.get_player("broke-tok")
    assert saved["inventory"] == []


@pytest.mark.asyncio
async def test_persistent_transition_keeps_debug_and_runs_shared_arrival(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    monkeypatch.delenv("PLAYER_DEBUG", raising=False)
    monkeypatch.setenv("TICK_ROUTER", "off")
    import core.main as main_module
    import core.engine.orchestrator as orch_module
    # Scripted clients must answer: no per-scene model override.
    monkeypatch.setattr(orch_module, "runtime_scene_llm", lambda level: None)
    monkeypatch.setattr(orch_module, "runtime_scene_tick_arrival", lambda level: None)
    from core.api.persistent_world import body_tile

    class _Scripted:
        def __init__(self, replies, model):
            self.replies = list(replies)
            self.prompts = []
            self.default_model = model

        async def generate(self, prompt, model=None):
            self.prompts.append(prompt)
            return self.replies.pop(0)

        async def close(self):
            pass

    leave = (
        "<response>\n### Player View\nYou take the west road.\n\n"
        "### Optional Object Updates\n{}\n\n### Grid Delta\n{}\n\n"
        "### Ending Status\n"
        '{"HasEnded": false, "HasWon": false, "HasLost": false, "Transitions": [{"TargetLevel": "oakhaven_market", '
        '"PersistencyKeys": ["Player_1", "Inventory"], '
        '"MessageToNewLevel": "Player_1 left through WestExit."}]}\n'
        "### Next Actions\n\n### Reaction Window\n20\n</response>"
    )
    stay = (
        "<response>\n### Player View\nYou wait.\n\n"
        "### Optional Object Updates\n{}\n\n### Grid Delta\n{}\n\n"
        "### Ending Status\n"
        '{"HasEnded": false, "HasWon": false, "HasLost": false, "NewLevel": "", '
        '"PersistencyKeys": [], "MessageToNewLevel": ""}\n'
        "### Next Actions\n\n### Reaction Window\n20\n</response>"
    )

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        host = await client.post("/sessions", json={"player_token": "arr-host", "display_name": "Host"})
        guest = await client.post("/sessions", json={"player_token": "arr-guest", "display_name": "Guest"})
        sid_h = host.json()["session_id"]
        sid_g = guest.json()["session_id"]
        started_h = await client.post(
            f"/sessions/{sid_h}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "arr-host", "display_name": "Host"},
        )
        started_g = await client.post(
            f"/sessions/{sid_g}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "arr-guest", "display_name": "Guest"},
        )
        assert started_h.status_code == 200 and started_g.status_code == 200
        host_body = main_module._sessions[sid_h]["members"][0]["body"]
        host_inv = main_module._sessions[sid_h]["members"][0]["inventory"]
        leave = leave.replace("Player_1", host_body).replace("Inventory", host_inv)
        # Guest walks to the market first and stays there.
        guest_room = pw.room_entry_for(sid_g)
        pw.move_player(
            player_session_id=sid_g,
            player_entry=main_module._sessions[sid_g],
            dest_room="oakhaven_market",
            repo=main_module._get_repo(),
            make_entry=main_module._make_persistent_room_entry,
        )
        market = pw.room_entry_for(sid_g)
        guest_body = main_module._sessions[sid_g]["members"][0]["body"]
        from core.api.persistent_world import cell_names, remove_body_from_grid

        def _put(session, body, tile):
            session.current_grid = remove_body_from_grid(session.current_grid, body)
            y, x = tile
            names = cell_names(session.current_grid[y][x])
            if body not in names:
                names.append(body)
            session.current_grid[y][x] = ";".join(names)

        def _tile_other_than(session, skip):
            for y, row in enumerate(session.current_grid or []):
                for x, _cell in enumerate(row):
                    if (y, x) != skip:
                        return (y, x)
            return (0, 0)

        # Guest already finished arriving in the market before Host walks over.
        guest_tile = (1, 1)
        _put(market["session"], guest_body, guest_tile)
        host_tile = _tile_other_than(market["session"], guest_tile)
        assert host_tile is not None and host_tile != guest_tile

        class _ArriveBesideGuest(_Scripted):
            async def generate(self, prompt, model=None):
                self.prompts.append(prompt)
                host_body = main_module._sessions[sid_h]["members"][0]["body"]
                gy, gx = guest_tile
                hy, hx = host_tile
                guest_cell = market["session"].current_grid[gy][gx]
                host_cell = market["session"].current_grid[hy][hx]
                host_names = [p for p in str(host_cell).split(";") if p.strip()]
                if host_body not in host_names:
                    host_names.append(host_body)
                return (
                    "<response>\n### Player View\nYou step in from the square.\n\n"
                    "### Optional Object Updates\n{}\n\n"
                    f"### Grid Delta\n{{\"{gy},{gx}\": \"{guest_cell}\", "
                    f"\"{hy},{hx}\": \"{';'.join(host_names)}\"}}\n\n"
                    "### Ending Status\n"
                    '{"HasEnded": false, "HasWon": false, "HasLost": false, "NewLevel": "", '
                    '"PersistencyKeys": [], "MessageToNewLevel": ""}\n'
                    "### Reaction Window\n20\n</response>"
                )

        square = pw.room_entry_for(sid_h)
        square["orchestrator"].llm_client = _Scripted([leave], "tick-model")
        arrival = _ArriveBesideGuest([], "arrival-model")
        monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)
        market["orchestrator"].llm_client = _Scripted([stay], "tick-model")

        turned = await client.post(f"/sessions/{sid_h}/command", json={"command": "go west"})
        assert turned.status_code == 200, turned.text
        body = turned.json()
        assert body["level_name"] == "oakhaven_market"
        kinds = [c.get("kind") for c in body.get("debug") or []]
        assert "arrival" in kinds
        assert any(kind and kind != "arrival" for kind in kinds)
        assert any(c.get("kind") == "arrival" and "WestExit" in str(c.get("prompt")) for c in body["debug"])
        market = pw.room_entry_for(sid_h)
        assert body_tile(market["session"].current_grid, guest_body) == guest_tile
        placed_host = body_tile(market["session"].current_grid, main_module._sessions[sid_h]["members"][0]["body"])
        assert placed_host == host_tile
        assert arrival.prompts and "WestExit" in arrival.prompts[0]
        assert "Do not return a Full Grid." in arrival.prompts[0]
        assert "The player came from '10_oakhaven_square'." in arrival.prompts[0]


def test_engine_spawn_helpers_have_no_tile_heuristics():
    import core.api.persistent_world as world

    assert not hasattr(world, "find_open_tile")
    assert not hasattr(world, "place_body")
    assert not hasattr(world, "_floor_like")
    source = open(world.__file__, encoding="utf-8").read()
    for token in ("townwall", "palisade", "cobble", "Healthy traveler (health 20/20); RigidBody"):
        assert token not in source


def test_starter_body_falls_back_to_level_data_or_empty():
    from core.api.persistent_world import spawn_player_in_room

    repo = LevelRepository("levels")
    session = GameSession(repo)
    session.load_level("10_oakhaven_square", trigger="persistent")
    spawn_player_in_room(
        session,
        display_name="Ned",
        body="Ned",
        inventory="Ned_Inventory",
        body_state="",
        sprite_description="",
        template={"Objects": {}},
        starter_inventory="[]",
        place=False,
    )
    assert session.current_objects["Ned"]["state"] == "ControlledBy: Ned"
    assert session.current_objects["Ned"]["sprite_description"] == ""
    assert "Healthy traveler" not in session.current_objects["Ned"]["state"]
    assert session.current_objects["Ned"]["sprite_description"] != "traveler"


def test_unknown_transition_destination_keeps_player_in_room():
    repo = LevelRepository("levels")
    store = get_world_store()
    entry = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "u", "name": "Una", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="una",
        player_entry=entry,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="una-tok", display_name="Una", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    dest = pw.move_player(
        player_session_id="una",
        player_entry=entry,
        dest_room="not_a_real_room",
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    assert dest == ""
    assert pw.player_meta("una")["room_id"] == "10_oakhaven_square"


def test_second_join_leaves_body_off_grid_for_arrival():
    from core.api.persistent_world import body_on_grid

    repo = LevelRepository("levels")
    store = get_world_store()
    host = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "h", "name": "Host", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    guest = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "g", "name": "Guest", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="host",
        player_entry=host,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="host-tok", display_name="Host", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    pw.join_room(
        player_session_id="guest",
        player_entry=guest,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="guest-tok", display_name="Guest", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    room = pw.room_entry_for("guest")
    guest_body = guest["members"][0]["body"]
    assert guest_body in room["session"].current_objects
    assert not body_on_grid(room["session"].current_grid, guest_body)
    assert guest.get("pending_join_arrival") is True


def _join_pair_for_transitions():
    repo = LevelRepository("levels")
    store = get_world_store()
    alice = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "a", "name": "Alice", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    bob = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "b", "name": "Bob", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="alice",
        player_entry=alice,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="alice-tx", display_name="Alice", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    pw.join_room(
        player_session_id="bob",
        player_entry=bob,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="bob-tx", display_name="Bob", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    return repo, store, alice, bob


def test_independent_transitions_different_exits_and_shoved_player():
    repo, store, alice, bob = _join_pair_for_transitions()
    sessions = {"alice": alice, "bob": bob}
    room = pw.room_entry_for("alice")
    alice_body = alice["members"][0]["body"]
    bob_body = bob["members"][0]["body"]
    room["session"].pending_shared_transitions = [
        {
            "target_level": "oakhaven_market",
            "persistency_keys": [alice_body, alice["members"][0]["inventory"]],
            "message_to_new_level": f"{alice_body} left through WestExit.",
            "persistent_player_data": {
                alice_body: copy.deepcopy(room["session"].current_objects[alice_body]),
                alice["members"][0]["inventory"]: copy.deepcopy(room["session"].current_objects[alice["members"][0]["inventory"]]),
                bob_body: copy.deepcopy(room["session"].current_objects[bob_body]),
            },
            "persistent_player_behaviors": {},
        },
        {
            "target_level": "oakhaven_gate",
            "persistency_keys": [bob_body, bob["members"][0]["inventory"]],
            "message_to_new_level": f"{bob_body} was pushed through NorthExit.",
            "persistent_player_data": {
                bob_body: copy.deepcopy(room["session"].current_objects[bob_body]),
                bob["members"][0]["inventory"]: copy.deepcopy(room["session"].current_objects[bob["members"][0]["inventory"]]),
            },
            "persistent_player_behaviors": {},
        },
    ]
    moved = pw.after_tick(
        "alice",
        alice,
        command="Alice (Player_1): go west",
        player_view="Alice leaves west; Bob is shoved north.",
        repo=repo,
        make_entry=_make_entry,
        store=store,
        session_lookup=sessions.get,
    )
    dests = {item["session_id"]: item["dest"] for item in moved}
    assert dests == {"alice": "oakhaven_market", "bob": "oakhaven_gate"}
    assert pw.player_meta("alice")["room_id"] == "oakhaven_market"
    assert pw.player_meta("bob")["room_id"] == "oakhaven_gate"
    market_objs = pw.room_entry_for("alice")["session"].current_objects
    gate_objs = pw.room_entry_for("bob")["session"].current_objects
    market_controllers = [
        str((obj or {}).get("state", "")) for obj in market_objs.values() if isinstance(obj, dict)
    ]
    gate_controllers = [
        str((obj or {}).get("state", "")) for obj in gate_objs.values() if isinstance(obj, dict)
    ]
    assert any("ControlledBy: Alice" in text for text in market_controllers)
    assert not any("ControlledBy: Bob" in text for text in market_controllers)
    assert any("ControlledBy: Bob" in text for text in gate_controllers)
    assert not any("ControlledBy: Alice" in text for text in gate_controllers)


def test_same_exit_moves_each_player_without_copying_stayers():
    repo, store, alice, bob = _join_pair_for_transitions()
    cara = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "c", "name": "Cara", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="cara",
        player_entry=cara,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="cara-tx", display_name="Cara", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    sessions = {"alice": alice, "bob": bob, "cara": cara}
    room = pw.room_entry_for("alice")
    keys_a = [alice["members"][0]["body"], alice["members"][0]["inventory"]]
    keys_b = [bob["members"][0]["body"], bob["members"][0]["inventory"]]
    room["session"].pending_shared_transitions = [
        {
            "target_level": "oakhaven_market",
            "persistency_keys": keys_a,
            "message_to_new_level": f"{keys_a[0]} left through WestExit.",
            "persistent_player_data": {k: copy.deepcopy(room["session"].current_objects[k]) for k in keys_a},
            "persistent_player_behaviors": {},
        },
        {
            "target_level": "oakhaven_market",
            "persistency_keys": keys_b,
            "message_to_new_level": f"{keys_b[0]} left through WestExit.",
            "persistent_player_data": {k: copy.deepcopy(room["session"].current_objects[k]) for k in keys_b},
            "persistent_player_behaviors": {},
        },
    ]
    moved = pw.after_tick(
        "alice",
        alice,
        command="both leave west",
        player_view="Alice and Bob take the west road.",
        repo=repo,
        make_entry=_make_entry,
        store=store,
        session_lookup=sessions.get,
    )
    assert {item["session_id"] for item in moved} == {"alice", "bob"}
    assert pw.player_meta("cara")["room_id"] == "10_oakhaven_square"
    market = pw.room_entry_for("alice")
    assert market is pw.room_entry_for("bob")
    cara_body = cara["members"][0]["body"]
    assert cara_body not in market["session"].current_objects
    square = pw.room_entry_for("cara")
    assert cara_body in square["session"].current_objects


def test_disconnect_with_others_present_queues_leave_note_and_keeps_body():
    repo, store, alice, bob = _join_pair_for_transitions()
    bob_body = bob["members"][0]["body"]
    pw.leave_room("bob", bob, store=store, remove_body=False)
    room = pw.room_entry_for("alice")
    assert bob_body in room["session"].current_objects
    notes = [n.get("text", "") for n in room.get("open_notes") or []]
    notes.extend(room["session"].prompt_notes or [])
    assert any("Bob has left" in str(text) for text in notes)
    assert pw.player_meta("bob") is None
    assert "alice" in pw.occupants(pw.player_meta("alice")["room_session_id"])


def _taken_detail(name: str) -> str:
    return f"The name '{name}' is already taken in this world. Please choose another name."


async def _start_named(client, token: str, display_name: str):
    created = await client.post("/sessions", json={"player_token": token, "display_name": display_name})
    sid = created.json()["session_id"]
    started = await client.post(
        f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
        json={"player_token": token, "display_name": display_name},
    )
    return sid, started


@pytest.mark.asyncio
async def test_duplicate_display_name_on_join_is_rejected_case_insensitively(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        _, first = await _start_named(client, "uniq-alice", "Alice")
        assert first.status_code == 200, first.text
        _, second = await _start_named(client, "uniq-alice-2", "alice")
        assert second.status_code == 409
        assert second.json()["detail"] == _taken_detail("alice")


@pytest.mark.asyncio
async def test_duplicate_display_name_on_rename_against_live_and_saved_players(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid_ann, started_ann = await _start_named(client, "ren-ann", "Ann")
        sid_ben, started_ben = await _start_named(client, "ren-ben", "Ben")
        assert started_ann.status_code == 200, started_ann.text
        assert started_ben.status_code == 200, started_ben.text

        live_taken = await client.post(f"/sessions/{sid_ann}/name", json={"name": "ben"})
        assert live_taken.status_code == 409
        assert live_taken.json()["detail"] == _taken_detail("ben")

        sid_cara, started_cara = await _start_named(client, "ren-cara", "Cara")
        assert started_cara.status_code == 200, started_cara.text
        closed = await client.post(f"/sessions/{sid_cara}/close")
        assert closed.status_code == 200
        assert store.get_player("ren-cara")["display_name"] == "Cara"
        assert pw.player_meta(sid_cara) is None

        offline_taken = await client.post(f"/sessions/{sid_ben}/name", json={"name": "cara"})
        assert offline_taken.status_code == 409
        assert offline_taken.json()["detail"] == _taken_detail("cara")


@pytest.mark.asyncio
async def test_player_can_keep_or_recase_their_own_display_name(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        sid, started = await _start_named(client, "case-tok", "alice")
        assert started.status_code == 200, started.text
        kept = await client.post(f"/sessions/{sid}/name", json={"name": "alice"})
        assert kept.status_code == 200, kept.text
        recased = await client.post(f"/sessions/{sid}/name", json={"name": "Alice"})
        assert recased.status_code == 200, recased.text
        assert recased.json()["name"] == "Alice"
        assert store.get_player("case-tok")["display_name"] == "Alice"

        reload = await client.post("/sessions", json={"player_token": "case-tok"})
        sid2 = reload.json()["session_id"]
        resumed = await client.post(
            f"/sessions/{sid2}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "case-tok", "display_name": "alice"},
        )
        assert resumed.status_code == 200, resumed.text
        assert store.get_player("case-tok")["display_name"] == "alice"


def test_same_display_name_is_allowed_in_a_different_persistent_world():
    store = get_world_store()
    first = pw.resolve_identity(
        player_token="world-a", display_name="Alice", world_id="oakhaven", store=store
    )
    second = pw.resolve_identity(
        player_token="world-b", display_name="Alice", world_id="other-realm", store=store
    )
    assert first["display_name"] == "Alice"
    assert second["display_name"] == "Alice"
    assert store.is_display_name_taken("oakhaven", "alice")
    assert store.is_display_name_taken("other-realm", "ALICE")


def test_default_display_names_skip_taken_names_and_old_duplicate_dbs_still_open(tmp_path):
    store = get_world_store()
    pw.resolve_identity(player_token="def-1", display_name="Player 1", world_id="oakhaven", store=store)
    generated = pw.next_default_display_name("oakhaven", store)
    assert generated == "Player 2"
    newbie = pw.resolve_identity(player_token="def-2", world_id="oakhaven", store=store)
    assert newbie["display_name"] == "Player 2"

    db_path = tmp_path / "legacy_duplicates.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE players (
            player_token TEXT PRIMARY KEY,
            resume_code TEXT NOT NULL UNIQUE,
            world_id TEXT NOT NULL,
            display_name TEXT NOT NULL DEFAULT '',
            language TEXT NOT NULL DEFAULT 'English',
            current_room TEXT NOT NULL DEFAULT '',
            body_state TEXT NOT NULL DEFAULT '',
            sprite_description TEXT NOT NULL DEFAULT '',
            inventory_json TEXT NOT NULL DEFAULT '[]',
            hotkeys_json TEXT NOT NULL DEFAULT '[]',
            hotkey_class TEXT NOT NULL DEFAULT '',
            last_seen REAL NOT NULL
        );
        """
    )
    now = time.time()
    conn.execute(
        "INSERT INTO players(player_token, resume_code, world_id, display_name, last_seen) VALUES (?, ?, ?, ?, ?)",
        ("legacy-a", "OAK-AAAA", "oakhaven", "Twin", now),
    )
    conn.execute(
        "INSERT INTO players(player_token, resume_code, world_id, display_name, last_seen) VALUES (?, ?, ?, ?, ?)",
        ("legacy-b", "OAK-BBBB", "oakhaven", "twin", now),
    )
    conn.commit()
    conn.close()

    legacy = WorldStore(db_path)
    assert legacy.get_player("legacy-a")["display_name"] == "Twin"
    assert legacy.is_display_name_taken("oakhaven", "TWIN")
    legacy.save_player(legacy.get_player("legacy-a"))
    with pytest.raises(DuplicateDisplayNameError):
        legacy.save_player({
            "player_token": "legacy-c",
            "resume_code": "OAK-CCCC",
            "world_id": "oakhaven",
            "display_name": "twin",
        })
    legacy.close()


# --- Regression: transition body key and arrival debug delivery ---

def _pw_reply(view, transitions="[]"):
    return (
        f"<response>\n### Player View\n{view}\n\n### Optional Object Updates\n{{}}\n\n### Grid Delta\n{{}}\n\n"
        "### Ending Status\n{\"HasEnded\": false, \"HasWon\": false, \"HasLost\": false, "
        f'"Transitions": {transitions}}}\n### Next Actions\n\n### Reaction Window\n20\n</response>'
    )


class _PwClient:
    default_model = "scripted"

    def __init__(self, replies=()):
        self.replies = list(replies)
        self.prompts = []

    async def generate(self, prompt, model=None):
        self.prompts.append(prompt)
        return self.replies.pop(0) if self.replies else _pw_reply("ok")

    async def close(self):
        pass


def _pw_patch_models(monkeypatch):
    import core.main as main_module
    import core.engine.orchestrator as orch_module

    monkeypatch.setenv("TICK_ROUTER", "off")
    monkeypatch.delenv("PLAYER_DEBUG", raising=False)
    monkeypatch.setattr(orch_module, "runtime_scene_llm", lambda level: None)
    monkeypatch.setattr(orch_module, "runtime_scene_tick_arrival", lambda level: None)
    arrival = _PwClient()
    monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)
    return main_module, arrival


def _pw_kinds(state):
    return [c.get("kind") for c in (state.get("debug") or [])]


def _pw_missed_kinds(state):
    return [c.get("kind") for t in (state.get("missed_ticks") or []) for c in (t.get("debug") or [])]


async def _pw_start(client, token, name, room="10_oakhaven_square"):
    sid = (await client.post("/sessions", json={"player_token": token, "display_name": name})).json()["session_id"]
    started = await client.post(
        f"/sessions/{sid}/start?starting_level={room}", json={"player_token": token, "display_name": name},
    )
    assert started.status_code == 200, started.text
    return sid, started.json()


def test_transition_into_occupied_room_keeps_own_body_key():
    repo = LevelRepository("levels")
    store = get_world_store()

    def entry(mid, name):
        return {
            "session": GameSession(repo),
            "orchestrator": None,
            "members": [{"member_id": mid, "name": name, "body": "Player_1", "inventory": "Inventory", "host": True}],
        }

    host, guest = entry("h", "Host"), entry("g", "Player 002")
    common = dict(world_id="oakhaven", repo=repo, make_entry=_make_entry, store=store)
    pw.join_room(player_session_id="host", player_entry=host, room_id="oakhaven_market",
                 identity=pw.resolve_identity(player_token="bk-host", display_name="Host", world_id="oakhaven", store=store),
                 **common)
    pw.join_room(player_session_id="guest", player_entry=guest, room_id="10_oakhaven_square",
                 identity=pw.resolve_identity(player_token="bk-guest", display_name="Player 002", world_id="oakhaven", store=store),
                 **common)
    guest_member = guest["members"][0]
    guest_member["body"], guest_member["inventory"] = "Player_002", "Player_002_Inventory"
    pw.move_player(player_session_id="guest", player_entry=guest, dest_room="oakhaven_market",
                   repo=repo, make_entry=_make_entry, store=store)
    assert pw.player_meta("guest")["room_id"] == "oakhaven_market"
    assert guest["members"][0]["body"] == "Player_002"
    assert guest["members"][0]["inventory"] == "Player_002_Inventory"
    objects = pw.room_entry_for("guest")["session"].current_objects
    assert "Player_002" in objects and "Player_002_2" not in objects


def test_transition_body_key_still_avoids_other_occupants():
    repo = LevelRepository("levels")
    store = get_world_store()

    def entry(mid, name):
        return {
            "session": GameSession(repo),
            "orchestrator": None,
            "members": [{"member_id": mid, "name": name, "body": "Player_1", "inventory": "Inventory", "host": True}],
        }

    host, guest = entry("h", "Host"), entry("g", "Player 002")
    common = dict(world_id="oakhaven", repo=repo, make_entry=_make_entry, store=store)
    pw.join_room(player_session_id="host", player_entry=host, room_id="oakhaven_market",
                 identity=pw.resolve_identity(player_token="bk2-host", display_name="Host", world_id="oakhaven", store=store),
                 **common)
    host["members"][0]["body"] = "Player_002"  # destination occupant already holds that key
    pw.join_room(player_session_id="guest", player_entry=guest, room_id="10_oakhaven_square",
                 identity=pw.resolve_identity(player_token="bk2-guest", display_name="Player 002", world_id="oakhaven", store=store),
                 **common)
    guest["members"][0]["body"] = "Player_002"
    pw.move_player(player_session_id="guest", player_entry=guest, dest_room="oakhaven_market",
                   repo=repo, make_entry=_make_entry, store=store)
    assert guest["members"][0]["body"] != "Player_002" or host["members"][0]["body"] != "Player_002"


@pytest.mark.asyncio
async def test_join_arrival_debug_reaches_player_on_start_and_state(monkeypatch):
    main_module, arrival = _pw_patch_models(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        host, _ = await _pw_start(client, "jad-host", "Host")
        guest, started = await _pw_start(client, "jad-guest", "Guest")
        assert main_module._sessions[guest]["members"][0]["body"] != main_module._sessions[host]["members"][0]["body"]
        assert "arrival" in _pw_kinds(started), _pw_kinds(started)

        # Rejoin after a restart: join leaves the arrival pending until GET /state runs it.
        entry = main_module._sessions[guest]
        member = entry["members"][0]
        entry["pending_join_arrival"] = True
        entry["pending_arrival"] = {
            "previous_level_id": "",
            "persistency_keys": [member["body"], member["inventory"]],
            "message_to_new_level": f"{member['body']} returns where they left off.",
            "dest": "10_oakhaven_square",
            "join": True,
        }
        before = len(arrival.prompts)
        state = (await client.get(f"/sessions/{guest}/state")).json()
        assert len(arrival.prompts) > before
        assert "arrival" in _pw_kinds(state) + _pw_missed_kinds(state), state.get("debug")
        assert not entry.get("pending_join_arrival")


@pytest.mark.asyncio
async def test_transition_arrival_debug_reaches_mover_on_command_and_clock(monkeypatch):
    main_module, arrival = _pw_patch_models(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for mode in ("command", "clock"):
            host, _ = await _pw_start(client, f"tad-host-{mode}", f"Host {mode}")
            guest, _ = await _pw_start(client, f"tad-guest-{mode}", f"Player 002 {mode}")
            await client.get(f"/sessions/{guest}/state")
            # Host waits in the market, so the guest arrives into an occupied room.
            main_module_move = pw.move_player
            main_module_move(
                player_session_id=host, player_entry=main_module._sessions[host], dest_room="oakhaven_market",
                repo=main_module._get_repo(), make_entry=main_module._make_persistent_room_entry,
            )
            body = main_module._sessions[guest]["members"][0]["body"]
            square = pw.room_entry_for(guest)
            leave = _pw_reply(
                "You leave west.",
                '[{"TargetLevel": "oakhaven_market", "PersistencyKeys": ["%s"], "MessageToNewLevel": "left west"}]' % body,
            )
            square["orchestrator"].llm_client = _PwClient([leave])
            if mode == "command":
                state = (await client.post(f"/sessions/{guest}/command", json={"command": "go west"})).json()
            else:
                room = main_module._room_entry(main_module._sessions[guest], guest)
                room["chain_pending"] = "wait"
                await main_module._mp_tick(guest, None, False)
                state = (await client.get(f"/sessions/{guest}/state")).json()
            assert pw.player_meta(guest)["room_id"] == "oakhaven_market", mode
            assert main_module._sessions[guest]["members"][0]["body"] == body, mode
            seen = _pw_kinds(state) + _pw_missed_kinds(state)
            assert "arrival" in seen, (mode, seen)


def _payload_for(session, keys):
    return {k: copy.deepcopy(session.current_objects[k]) for k in keys if k in session.current_objects}


def test_carry_transition_matching_ignores_join_and_key_order():
    repo = LevelRepository("levels")
    store = get_world_store()
    first = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "b", "name": "Player 005", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    second = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "a", "name": "Player 004", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="p005",
        player_entry=first,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="carry-005", display_name="Player 005", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    pw.join_room(
        player_session_id="p004",
        player_entry=second,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="carry-004", display_name="Player 004", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    sessions = {"p005": first, "p004": second}
    room = pw.room_entry_for("p004")
    body_004 = second["members"][0]["body"]
    inv_004 = second["members"][0]["inventory"]
    body_005 = first["members"][0]["body"]
    inv_005 = first["members"][0]["inventory"]
    carry_keys = [body_004, inv_004, body_005, inv_005]
    solo_keys = [inv_005, body_005]
    room["session"].pending_shared_transitions = [
        {
            "target_level": "oakhaven_market",
            "persistency_keys": carry_keys,
            "message_to_new_level": f"{body_004} carried {body_005} through WestExit.",
            "persistent_player_data": _payload_for(room["session"], carry_keys),
            "persistent_player_behaviors": {},
        },
        {
            "target_level": "oakhaven_market",
            "persistency_keys": solo_keys,
            "message_to_new_level": f"{body_005} left through WestExit.",
            "persistent_player_data": _payload_for(room["session"], solo_keys),
            "persistent_player_behaviors": {},
        },
    ]
    moved = pw.after_tick(
        "p004",
        second,
        command="carry west",
        player_view="Player 004 carries Player 005 west.",
        repo=repo,
        make_entry=_make_entry,
        store=store,
        session_lookup=sessions.get,
    )
    dests = {item["session_id"]: item["dest"] for item in moved}
    assert dests == {"p004": "oakhaven_market", "p005": "oakhaven_market"}
    assert pw.player_meta("p004")["room_id"] == "oakhaven_market"
    assert pw.player_meta("p005")["room_id"] == "oakhaven_market"


def test_combined_group_exit_moves_every_listed_player():
    repo, store, alice, bob = _join_pair_for_transitions()
    sessions = {"alice": alice, "bob": bob}
    room = pw.room_entry_for("alice")
    keys = [
        bob["members"][0]["inventory"],
        alice["members"][0]["body"],
        bob["members"][0]["body"],
        alice["members"][0]["inventory"],
    ]
    room["session"].pending_shared_transitions = [
        {
            "target_level": "oakhaven_gate",
            "persistency_keys": keys,
            "message_to_new_level": "Alice and Bob left through NorthExit.",
            "persistent_player_data": _payload_for(room["session"], keys),
            "persistent_player_behaviors": {},
        },
    ]
    moved = pw.after_tick(
        "alice",
        alice,
        command="both leave north",
        player_view="Alice and Bob take the north road.",
        repo=repo,
        make_entry=_make_entry,
        store=store,
        session_lookup=sessions.get,
    )
    assert {item["session_id"] for item in moved} == {"alice", "bob"}
    assert pw.player_meta("alice")["room_id"] == "oakhaven_gate"
    assert pw.player_meta("bob")["room_id"] == "oakhaven_gate"


def test_npc_transition_moves_object_into_empty_and_occupied_rooms():
    repo = LevelRepository("levels")
    store = get_world_store()
    host = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "h", "name": "Host", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    guest = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "g", "name": "Guest", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    pw.join_room(
        player_session_id="host-npc",
        player_entry=host,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="npc-host", display_name="Host", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    square = pw.room_entry_for("host-npc")
    assert "TownElder" in square["session"].current_objects
    square["session"].pending_shared_transitions = [
        {
            "target_level": "oakhaven_tavern",
            "persistency_keys": ["TownElder"],
            "message_to_new_level": "TownElder fled through EastExit.",
            "persistent_player_data": _payload_for(square["session"], ["TownElder"]),
            "persistent_player_behaviors": {},
        },
        {
            "target_level": "no_such_room",
            "persistency_keys": ["Bench"],
            "message_to_new_level": "A bench slides away.",
            "persistent_player_data": _payload_for(square["session"], ["Bench"]),
            "persistent_player_behaviors": {},
        },
    ]
    moved = pw.after_tick(
        "host-npc",
        host,
        command="wait",
        player_view="The elder hurries east.",
        repo=repo,
        make_entry=_make_entry,
        store=store,
        session_lookup={"host-npc": host}.get,
    )
    assert moved == []
    assert "TownElder" not in square["session"].current_objects
    tavern = pw.live_room_entry(pw.room_session_id("oakhaven", "oakhaven_tavern"))
    assert tavern is not None
    assert "TownElder" in tavern["session"].current_objects
    assert "Bench" in square["session"].current_objects
    events = host.get("pending_world_events") or []
    assert events and events[0]["dest"] == "oakhaven_tavern"
    assert events[0]["occupied"] is False

    pw.join_room(
        player_session_id="guest-npc",
        player_entry=guest,
        world_id="oakhaven",
        room_id="oakhaven_market",
        identity=pw.resolve_identity(player_token="npc-guest", display_name="Guest", world_id="oakhaven", store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    square["session"].current_objects["TownElder"] = copy.deepcopy(tavern["session"].current_objects["TownElder"])
    square["session"].pending_shared_transitions = [
        {
            "target_level": "oakhaven_market",
            "persistency_keys": ["TownElder"],
            "message_to_new_level": "TownElder fled through WestExit.",
            "persistent_player_data": _payload_for(square["session"], ["TownElder"]),
            "persistent_player_behaviors": {},
        },
    ]
    pw.after_tick(
        "host-npc",
        host,
        command="wait",
        player_view="The elder hurries west.",
        repo=repo,
        make_entry=_make_entry,
        store=store,
        session_lookup={"host-npc": host}.get,
    )
    market = pw.room_entry_for("guest-npc")
    assert "TownElder" in market["session"].current_objects
    assert "TownElder" not in square["session"].current_objects
    occupied_events = host.get("pending_world_events") or []
    assert occupied_events and occupied_events[0]["occupied"] is True


def _event_reply(view, transitions="[]", updates="{}", delta="{}", continue_=False):
    cont = "true" if continue_ else "false"
    return (
        f"<response>\n### Player View\n{view}\n\n### Optional Object Updates\n{updates}\n\n"
        f"### Grid Delta\n{delta}\n\n### Ending Status\n"
        '{"HasEnded": false, "HasWon": false, "HasLost": false, '
        f'"Continue": {cont}, '
        f'"Transitions": {transitions}}}\n### Reaction Window\n20\n</response>'
    )


def _place_key_delta(session, key):
    grid = session.current_grid or []
    for y, row in enumerate(grid):
        for x, cell in enumerate(row):
            names = [p for p in str(cell).split(";") if p.strip()]
            if key not in names:
                names.append(key)
                return json_delta(y, x, names)
    return "{}"


def json_delta(y, x, names):
    import json as _json
    return _json.dumps({f"{y},{x}": ";".join(names)})


class _EventArrival(_PwClient):
    def __init__(self, by_room):
        super().__init__()
        self.by_room = by_room

    async def generate(self, prompt, model=None):
        self.prompts.append(prompt)
        if "Innkeeper Pell" in prompt:
            room = "oakhaven_tavern"
        elif "Blacksmith Forge" in prompt:
            room = "oakhaven_market"
        elif "Town Guard Bren" in prompt:
            room = "oakhaven_gate"
        elif "Woodcutter Osric" in prompt:
            room = "oakhaven_whereabouts"
        elif "AlphaWolf" in prompt:
            room = "oakhaven_forest_wolves"
        else:
            room = "10_oakhaven_square"
        handler = self.by_room.get(room)
        if handler is None:
            return _event_reply("The room settles.")
        return handler(prompt)


@pytest.mark.asyncio
async def test_npc_arrival_event_tick_runs_in_occupied_room(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    main_module, _arrival = _pw_patch_models(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        host, _ = await _pw_start(client, "npc-occ-host", "Host")
        guest, _ = await _pw_start(client, "npc-occ-guest", "Guest")
        pw.move_player(
            player_session_id=guest,
            player_entry=main_module._sessions[guest],
            dest_room="oakhaven_tavern",
            repo=main_module._get_repo(),
            make_entry=main_module._make_persistent_room_entry,
        )
        square = pw.room_entry_for(host)
        leave = _pw_reply(
            "The elder hurries east.",
            '[{"TargetLevel": "oakhaven_tavern", "PersistencyKeys": ["TownElder"], '
            '"MessageToNewLevel": "TownElder fled through EastExit."}]',
        )
        square["orchestrator"].llm_client = _PwClient([leave])

        def tavern_event(prompt):
            tavern = pw.room_entry_for(guest)
            return _event_reply("Mara hurries in from the square.", delta=_place_key_delta(tavern["session"], "TownElder"))

        arrival = _EventArrival({"oakhaven_tavern": tavern_event})
        monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)
        turned = await client.post(f"/sessions/{host}/command", json={"command": "wait"})
        assert turned.status_code == 200, turned.text
        tavern = pw.room_entry_for(guest)
        assert "TownElder" in tavern["session"].current_objects
        assert "TownElder" not in pw.room_entry_for(host)["session"].current_objects
        assert any("arrival or cross-room event" in prompt for prompt in arrival.prompts)
        guest_state = (await client.get(f"/sessions/{guest}/state")).json()
        assert "TownElder" in str(guest_state.get("objects") or guest_state)


@pytest.mark.asyncio
async def test_pure_signal_wakes_empty_room_and_returns_npc(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    main_module, _arrival = _pw_patch_models(monkeypatch)
    store = get_world_store()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        host, _ = await _pw_start(client, "sig-host", "Host")
        square = pw.room_entry_for(host)
        leave = _pw_reply(
            "A shout rings east.",
            '[{"TargetLevel": "oakhaven_tavern", "PersistencyKeys": [], '
            '"MessageToNewLevel": "A shout carries from the square."}]',
        )
        square["orchestrator"].llm_client = _PwClient([leave])

        def tavern_event(prompt):
            assert "A shout carries from the square." in prompt
            assert "the player's arrival" not in prompt
            updates = (
                '{"TownElder": {"z_index": 400, "in_grid": true, '
                '"state": "Town Elder Mara, health 8/8; RigidBody", '
                '"sprite_description": "older woman town elder"}}'
            )
            transitions = (
                '[{"TargetLevel": "10_oakhaven_square", "PersistencyKeys": ["TownElder"], '
                '"MessageToNewLevel": "TownElder ran back through WestExit."}]'
            )
            return _event_reply("The shout startles someone in the tavern.", updates=updates, transitions=transitions)

        def square_event(prompt):
            room = pw.room_entry_for(host)
            return _event_reply("Mara hurries back into the square.", delta=_place_key_delta(room["session"], "TownElder"))

        arrival = _EventArrival({
            "oakhaven_tavern": tavern_event,
            "10_oakhaven_square": square_event,
        })
        monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)
        turned = await client.post(f"/sessions/{host}/command", json={"command": "shout east"})
        assert turned.status_code == 200, turned.text
        square = pw.room_entry_for(host)
        assert "TownElder" in square["session"].current_objects
        saved = store.get_room("oakhaven", "oakhaven_tavern")
        assert saved is not None
        tavern_objects = (saved.get("level") or {}).get("Objects") or {}
        assert "TownElder" not in tavern_objects
        assert any("A shout carries from the square." in prompt for prompt in arrival.prompts)
        assert any("TownElder ran back through WestExit." in prompt for prompt in arrival.prompts)


@pytest.mark.asyncio
async def test_wake_on_event_stops_after_four_hops(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    main_module, _arrival = _pw_patch_models(monkeypatch)
    store = get_world_store()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        host, _ = await _pw_start(client, "hop-host", "Host")
        square = pw.room_entry_for(host)
        leave = _pw_reply(
            "A signal races east.",
            '[{"TargetLevel": "oakhaven_tavern", "PersistencyKeys": [], '
            '"MessageToNewLevel": "A signal races to the tavern."}]',
        )
        square["orchestrator"].llm_client = _PwClient([leave])

        def tavern_event(prompt):
            updates = (
                '{"TownElder": {"z_index": 400, "in_grid": true, '
                '"state": "Town Elder Mara, health 8/8; RigidBody", '
                '"sprite_description": "older woman town elder"}}'
            )
            transitions = (
                '[{"TargetLevel": "oakhaven_market", "PersistencyKeys": ["TownElder"], '
                '"MessageToNewLevel": "TownElder fled through a side lane."}]'
            )
            return _event_reply("The tavern empties toward the market.", updates=updates, transitions=transitions)

        def relay_event(room_id, next_level, view):
            def handler(prompt):
                transitions = (
                    '[{"TargetLevel": "' + next_level + '", "PersistencyKeys": ["TownElder"], '
                    '"MessageToNewLevel": "TownElder fled onward."}]'
                )
                live = pw.live_room_entry(pw.room_session_id("oakhaven", room_id))
                delta = _place_key_delta(live["session"], "TownElder") if live else "{}"
                return _event_reply(view, transitions=transitions, delta=delta)
            return handler

        arrival = _EventArrival({
            "oakhaven_tavern": tavern_event,
            "oakhaven_market": relay_event("oakhaven_market", "oakhaven_gate", "The elder reaches the market and keeps going."),
            "oakhaven_gate": relay_event("oakhaven_gate", "oakhaven_whereabouts", "The elder passes the gate and keeps going."),
            "oakhaven_whereabouts": relay_event("oakhaven_whereabouts", "oakhaven_forest_wolves", "The elder heads into the forest."),
        })
        monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)
        turned = await client.post(f"/sessions/{host}/command", json={"command": "signal east"})
        assert turned.status_code == 200, turned.text
        whereabouts = store.get_room("oakhaven", "oakhaven_whereabouts")
        assert whereabouts is not None
        whereabouts_objects = (whereabouts.get("level") or {}).get("Objects") or {}
        assert "TownElder" in whereabouts_objects
        assert any("Woodcutter Osric" in prompt for prompt in arrival.prompts)
        wolves_live = pw.live_room_entry(pw.room_session_id("oakhaven", "oakhaven_forest_wolves"))
        wolves_saved = store.get_room("oakhaven", "oakhaven_forest_wolves")
        wolves_objects = ((wolves_saved or {}).get("level") or {}).get("Objects") or {}
        assert wolves_live is None
        assert "TownElder" not in wolves_objects
        assert not any("AlphaWolf" in prompt for prompt in arrival.prompts)


def _tavern_event_prompts(arrival):
    return [prompt for prompt in arrival.prompts if "Innkeeper Pell" in prompt]


async def _wake_empty_tavern(client, main_module, host, tavern_event, monkeypatch, command="shout east"):
    square = pw.room_entry_for(host)
    leave = _pw_reply(
        "A shout rings east.",
        '[{"TargetLevel": "oakhaven_tavern", "PersistencyKeys": [], '
        '"MessageToNewLevel": "A shout carries from the square."}]',
    )
    square["orchestrator"].llm_client = _PwClient([leave])
    arrival = _EventArrival({"oakhaven_tavern": tavern_event})
    monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)
    turned = await client.post(f"/sessions/{host}/command", json={"command": command})
    assert turned.status_code == 200, turned.text
    return arrival


@pytest.mark.asyncio
async def test_empty_room_continue_false_stops_after_one_tick(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    monkeypatch.setattr(pw, "EMPTY_ROOM_CONTINUE_INTERVAL_S", 0)
    main_module, _arrival = _pw_patch_models(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        host, _ = await _pw_start(client, "cont-false-host", "Host")
        ticks = {"n": 0}

        def tavern_event(prompt):
            ticks["n"] += 1
            return _event_reply("The tavern hears the shout and settles.", continue_=False)

        arrival = await _wake_empty_tavern(client, main_module, host, tavern_event, monkeypatch)
        await pw.wait_empty_room_continuations()
        assert ticks["n"] == 1
        assert len(_tavern_event_prompts(arrival)) == 1
        assert pw.live_room_entry(pw.room_session_id("oakhaven", "oakhaven_tavern")) is None


@pytest.mark.asyncio
async def test_empty_room_continue_true_runs_until_false_and_emits_later_transition(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    monkeypatch.setattr(pw, "EMPTY_ROOM_CONTINUE_INTERVAL_S", 0)
    main_module, _arrival = _pw_patch_models(monkeypatch)
    store = get_world_store()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        host, _ = await _pw_start(client, "cont-true-host", "Host")
        ticks = {"n": 0}

        def tavern_event(prompt):
            ticks["n"] += 1
            if ticks["n"] < 3:
                return _event_reply(
                    f"The elder is still walking toward the west door ({ticks['n']}).",
                    continue_=True,
                )
            transitions = (
                '[{"TargetLevel": "10_oakhaven_square", "PersistencyKeys": ["TownElder"], '
                '"MessageToNewLevel": "TownElder ran back through WestExit."}]'
            )
            updates = (
                '{"TownElder": {"z_index": 400, "in_grid": true, '
                '"state": "Town Elder Mara, health 8/8; RigidBody", '
                '"sprite_description": "older woman town elder"}}'
            )
            return _event_reply(
                "The elder reaches the west door and leaves.",
                updates=updates,
                transitions=transitions,
                continue_=False,
            )

        def square_event(prompt):
            room = pw.room_entry_for(host)
            return _event_reply(
                "Mara hurries back into the square.",
                delta=_place_key_delta(room["session"], "TownElder"),
            )

        square = pw.room_entry_for(host)
        leave = _pw_reply(
            "A shout rings east.",
            '[{"TargetLevel": "oakhaven_tavern", "PersistencyKeys": [], '
            '"MessageToNewLevel": "A shout carries from the square."}]',
        )
        square["orchestrator"].llm_client = _PwClient([leave])
        arrival = _EventArrival({
            "oakhaven_tavern": tavern_event,
            "10_oakhaven_square": square_event,
        })
        monkeypatch.setattr(main_module, "_get_arrival_client", lambda: arrival)
        turned = await client.post(f"/sessions/{host}/command", json={"command": "shout east"})
        assert turned.status_code == 200, turned.text
        await pw.wait_empty_room_continuations()
        assert ticks["n"] == 3
        square = pw.room_entry_for(host)
        assert "TownElder" in square["session"].current_objects
        saved = store.get_room("oakhaven", "oakhaven_tavern")
        tavern_objects = ((saved or {}).get("level") or {}).get("Objects") or {}
        assert "TownElder" not in tavern_objects
        assert any("TownElder ran back through WestExit." in prompt for prompt in arrival.prompts)


@pytest.mark.asyncio
async def test_empty_room_continue_caps_at_ten_ticks(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    monkeypatch.setattr(pw, "EMPTY_ROOM_CONTINUE_INTERVAL_S", 0)
    main_module, _arrival = _pw_patch_models(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        host, _ = await _pw_start(client, "cont-cap-host", "Host")
        ticks = {"n": 0}

        def tavern_event(prompt):
            ticks["n"] += 1
            return _event_reply("The reaction is still in motion.", continue_=True)

        arrival = await _wake_empty_tavern(client, main_module, host, tavern_event, monkeypatch)
        await pw.wait_empty_room_continuations()
        assert ticks["n"] == 10
        assert len(_tavern_event_prompts(arrival)) == 10
        assert pw.live_room_entry(pw.room_session_id("oakhaven", "oakhaven_tavern")) is None


@pytest.mark.asyncio
async def test_player_join_cancels_empty_room_continuation(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    # Keep the follow-up pending long enough that the wake request can finish first.
    monkeypatch.setattr(pw, "EMPTY_ROOM_CONTINUE_INTERVAL_S", 30)
    main_module, _arrival = _pw_patch_models(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        host, _ = await _pw_start(client, "cont-join-host", "Host")
        ticks = {"n": 0}

        def tavern_event(prompt):
            if "arrival or cross-room event" not in prompt:
                return _event_reply("A guest steps into the tavern.")
            ticks["n"] += 1
            return _event_reply("The elder is still walking toward the door.", continue_=True)

        await _wake_empty_tavern(client, main_module, host, tavern_event, monkeypatch)
        assert ticks["n"] == 1
        tavern_sid = pw.room_session_id("oakhaven", "oakhaven_tavern")
        pending = pw._EMPTY_CONTINUE_TASKS.get(tavern_sid)
        assert pending is not None and not pending.done()
        guest, _ = await _pw_start(client, "cont-join-guest", "Guest", room="oakhaven_tavern")
        assert guest
        await pw.wait_empty_room_continuations()
        assert ticks["n"] == 1
        tavern = pw.room_entry_for(guest)
        assert tavern is not None
        leftover = pw._EMPTY_CONTINUE_TASKS.get(tavern_sid)
        assert leftover is None or leftover.done()


def test_resolve_world_id_defaults_and_sanitizes():
    assert resolve_world_id("oakhaven", None) == "oakhaven"
    assert resolve_world_id("oakhaven", "") == "oakhaven"
    assert resolve_world_id("oakhaven", "  ") == "oakhaven"
    assert resolve_world_id("oakhaven", "oakhaven") == "oakhaven"
    assert resolve_world_id("oakhaven", "a") == "oakhaven__a"
    assert resolve_world_id("oakhaven", " b! ") == "oakhaven__b"
    long_shard = "x" * 40
    assert resolve_world_id("oakhaven", long_shard) == "oakhaven__" + ("x" * 32)


def test_room_session_id_keeps_long_shards_distinct():
    shard_a = resolve_world_id("oakhaven", "a" * 32)
    shard_b = resolve_world_id("oakhaven", "b" * 32)
    sid_a = room_session_id(shard_a, "10_oakhaven_square")
    sid_b = room_session_id(shard_b, "10_oakhaven_square")
    default_sid = room_session_id("oakhaven", "10_oakhaven_square")
    assert sid_a != sid_b
    assert sid_a != default_sid
    assert shard_a in sid_a
    assert shard_b in sid_b
    assert default_sid == "pw-oakhaven-10_oakhaven_square"


def test_world_shards_isolate_rooms_players_names_and_transitions():
    repo = LevelRepository("levels")
    store = get_world_store()
    world_a = resolve_world_id("oakhaven", "a")
    world_b = resolve_world_id("oakhaven", "b")

    def entry(mid, name):
        return {
            "session": GameSession(repo),
            "orchestrator": None,
            "members": [{"member_id": mid, "name": name, "body": "Player_1", "inventory": "Inventory", "host": True}],
        }

    alice = entry("a", "Mira")
    bob = entry("b", "Mira")
    pw.join_room(
        player_session_id="shard-a",
        player_entry=alice,
        world_id=world_a,
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="shard-a-tok", display_name="Mira", world_id=world_a, store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    pw.join_room(
        player_session_id="shard-b",
        player_entry=bob,
        world_id=world_b,
        room_id="10_oakhaven_square",
        identity=pw.resolve_identity(player_token="shard-b-tok", display_name="Mira", world_id=world_b, store=store),
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    room_a = pw.room_entry_for("shard-a")
    room_b = pw.room_entry_for("shard-b")
    assert room_a is not room_b
    assert "TownWell" in room_a["session"].current_objects
    assert "TownWell" in room_b["session"].current_objects
    inv_a = alice["members"][0]["inventory"]
    inv_b = bob["members"][0]["inventory"]
    assert "15 gold" in str(room_a["session"].current_objects[inv_a]["state"])
    assert "15 gold" in str(room_b["session"].current_objects[inv_b]["state"])
    dest = pw.move_player(
        player_session_id="shard-a",
        player_entry=alice,
        dest_room="oakhaven_market",
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    assert dest == "oakhaven_market"
    assert pw.player_meta("shard-a")["room_id"] == "oakhaven_market"
    assert pw.player_meta("shard-b")["room_id"] == "10_oakhaven_square"
    assert pw.player_meta("shard-a")["world_id"] == world_a
    assert pw.player_meta("shard-b")["world_id"] == world_b
    assert store.get_player("shard-a-tok")["world_id"] == world_a
    assert store.get_player("shard-b-tok")["world_id"] == world_b
    assert store.get_room(world_a, "oakhaven_market") is not None
    assert store.get_room(world_b, "oakhaven_market") is None
    assert store.list_players(world_a)[0]["display_name"] == "Mira"
    assert store.list_players(world_b)[0]["display_name"] == "Mira"


@pytest.mark.asyncio
async def test_default_start_keeps_oakhaven_world_id(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/sessions", json={"player_token": "default-world-tok", "display_name": "Ada"})
        sid = created.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "default-world-tok", "display_name": "Ada"},
        )
        assert started.status_code == 200, started.text
        assert started.json().get("persistent_world") == "oakhaven"
        saved = store.get_player("default-world-tok")
        assert saved is not None
        assert saved["world_id"] == "oakhaven"
        assert store.get_room("oakhaven", "10_oakhaven_square") is not None


@pytest.mark.asyncio
async def test_http_world_shards_are_isolated_and_load_oakhaven(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid_a = (await client.post("/sessions", json={"player_token": "http-a", "display_name": "Mira", "world": "a"})).json()["session_id"]
        start_a = await client.post(
            f"/sessions/{sid_a}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "http-a", "display_name": "Mira", "world": "a"},
        )
        sid_b = (await client.post("/sessions", json={"player_token": "http-b", "display_name": "Mira", "world": "b"})).json()["session_id"]
        start_b = await client.post(
            f"/sessions/{sid_b}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "http-b", "display_name": "Mira", "world": "b"},
        )
        assert start_a.status_code == 200, start_a.text
        assert start_b.status_code == 200, start_b.text
        body_a = start_a.json()
        body_b = start_b.json()
        assert body_a.get("persistent_world") == "oakhaven__a"
        assert body_b.get("persistent_world") == "oakhaven__b"
        assert body_a["level_name"] == "10_oakhaven_square"
        assert body_b["level_name"] == "10_oakhaven_square"
        assert "TownWell" in body_a["objects"]
        assert "TownWell" in body_b["objects"]
        inv_a = next(k for k in body_a["objects"] if str(k).endswith("Inventory") or k == "Inventory")
        inv_b = next(k for k in body_b["objects"] if str(k).endswith("Inventory") or k == "Inventory")
        assert "15 gold" in str(body_a["objects"][inv_a].get("state", ""))
        assert "15 gold" in str(body_b["objects"][inv_b].get("state", ""))
        assert store.get_player("http-a")["world_id"] == "oakhaven__a"
        assert store.get_player("http-b")["world_id"] == "oakhaven__b"
        room_a = pw.room_entry_for(sid_a)
        room_b = pw.room_entry_for(sid_b)
        assert room_a is not room_b
        names_a = [
            str(obj.get("state", ""))
            for obj in room_a["session"].current_objects.values()
            if isinstance(obj, dict)
        ]
        names_b = [
            str(obj.get("state", ""))
            for obj in room_b["session"].current_objects.values()
            if isinstance(obj, dict)
        ]
        assert any("ControlledBy: Mira" in text for text in names_a)
        assert any("ControlledBy: Mira" in text for text in names_b)
        assert pw.room_session_id("oakhaven__a", "10_oakhaven_square") != pw.room_session_id(
            "oakhaven__b", "10_oakhaven_square"
        )


@pytest.mark.asyncio
async def test_explicit_shard_does_not_reuse_default_oakhaven_token(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    store = get_world_store()
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid = (await client.post("/sessions", json={"player_token": "shared-browser-tok", "display_name": "Ada"})).json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "shared-browser-tok", "display_name": "Ada"},
        )
        assert started.status_code == 200, started.text
        resume = started.json()["resume_code"]
        shard_sid = (await client.post("/sessions", json={"player_token": "shared-browser-tok", "world": "b"})).json()["session_id"]
        shard = await client.post(
            f"/sessions/{shard_sid}/start?use_mock=true&starting_level=10_oakhaven_square",
            json={"player_token": "shared-browser-tok", "resume_code": resume, "world": "b", "display_name": "Bea"},
        )
        assert shard.status_code == 200, shard.text
        assert shard.json().get("persistent_world") == "oakhaven__b"
        default_player = store.get_player("shared-browser-tok")
        assert default_player is not None
        assert default_player["world_id"] == "oakhaven"
        assert default_player["resume_code"] == resume
        shard_token = shard.json()["player_token"]
        assert shard_token != "shared-browser-tok"
        shard_player = store.get_player(shard_token)
        assert shard_player is not None
        assert shard_player["world_id"] == "oakhaven__b"


def test_rejoin_after_death_cancels_stale_leave_note_for_new_body():
    repo, store, alice, bob = _join_pair_for_transitions()
    alice_body = alice["members"][0]["body"]
    room = pw.room_entry_for("bob")
    pw.leave_room("alice", alice, store=store, remove_body=False)
    notes = [n.get("text", "") for n in room.get("open_notes") or []]
    assert f"Alice has left. Mention it and remove {alice_body}." in notes
    # Death wiped the saved body state: the leftover corpse is not reclaimed, a new body is spawned.
    again = {
        "session": GameSession(repo),
        "orchestrator": None,
        "members": [{"member_id": "a2", "name": "Alice", "body": "Player_1", "inventory": "Inventory", "host": True}],
    }
    identity = pw.resolve_identity(player_token="alice-tx", display_name="Alice", world_id="oakhaven", store=store)
    identity["body_state"] = ""
    pw.join_room(
        player_session_id="alice2",
        player_entry=again,
        world_id="oakhaven",
        room_id="10_oakhaven_square",
        identity=identity,
        repo=repo,
        make_entry=_make_entry,
        store=store,
    )
    new_body = again["members"][0]["body"]
    assert new_body != alice_body
    room = pw.room_entry_for("bob")
    assert not [n for n in room.get("open_notes") or [] if n.get("kind") == "leave"]
    assert not any("Alice has left" in str(t) for t in room["session"].prompt_notes or [])
    assert new_body in room["session"].current_objects


def test_leave_note_names_body_and_is_done_once_body_is_gone():
    import core.main as main_module

    repo, store, alice, bob = _join_pair_for_transitions()
    bob_body = bob["members"][0]["body"]
    bob_inv = bob["members"][0]["inventory"]
    pw.leave_room("bob", bob, store=store, remove_body=False)
    room = pw.room_entry_for("alice")
    note = next(n for n in room["open_notes"] if n.get("kind") == "leave")
    assert note["text"] == f"Bob has left. Mention it and remove {bob_body}."
    objects = room["session"].current_objects
    objects.pop(bob_body, None)
    objects[bob_inv] = {"state": "[]", "in_grid": False}  # inventory lingers
    assert main_module._note_done(note, objects)
    main_module._after_tick_notes(pw.room_entry_for("alice"))
    assert not [n for n in room.get("open_notes") or [] if n.get("kind") == "leave"]


def test_connected_players_stale_leave_note_is_dropped_after_tick():
    import core.main as main_module

    repo, store, alice, bob = _join_pair_for_transitions()
    main_module._sessions["alice"] = alice
    main_module._sessions["bob"] = bob
    room = pw.room_entry_for("alice")
    bob_body = bob["members"][0]["body"]
    text = f"Bob has left. Mention it and remove {bob_body}."
    room.setdefault("open_notes", []).append(
        {"kind": "leave", "text": text, "tries": 0, "name": "Bob", "keys": [bob_body]}
    )
    room["session"].prompt_notes.append(text)
    main_module._after_tick_notes(room)
    assert not [n for n in room.get("open_notes") or [] if n.get("kind") == "leave"]
    assert text not in room["session"].prompt_notes



def _win_response(original, body: str):
    def win(self, player_input: str) -> str:
        if self._one_tool_3():
            # Prompt Warrior rooms answer with one JSON object.
            return json.dumps({
                "player_view": "Ben steps out through the open gate.",
                "object_updates": {},
                "grid_delta": {},
                "ending_status": {
                    "HasEnded": False,
                    "HasWon": True,
                    "HasLost": False,
                    "EndedPlayers": [body],
                    "Transitions": [],
                },
            })
        text = original(self, player_input)
        ending = (
            "### Ending Status\n"
            "{\n"
            '  "HasEnded": false,\n'
            '  "HasWon": true,\n'
            '  "HasLost": false,\n'
            f'  "EndedPlayers": ["{body}"],\n'
            '  "Transitions": []\n'
            "}\n"
        )
        if "### Ending Status" in text:
            head, rest = text.split("### Ending Status", 1)
            tail = "</response>" + rest.rsplit("</response>", 1)[1] if "</response>" in rest else ""
            return head + ending + tail
        return text.replace("</response>", ending + "</response>")

    return win


async def _win_and_restart(client, monkeypatch, *, level: str, entry_room: str, tag: str, world: str = "") -> None:
    import core.main as main_module
    from core.sprites import player_sprites

    store = get_world_store()
    tok_a, tok_b = f"{tag}-a", f"{tag}-b"
    extra = {"world": world} if world else {}
    sid_a = (await client.post("/sessions", json={"player_token": tok_a, "display_name": "Ann", **extra})).json()["session_id"]
    sid_b = (await client.post("/sessions", json={"player_token": tok_b, "display_name": "Ben", **extra})).json()["session_id"]
    for sid, tok, name in ((sid_a, tok_a, "Ann"), (sid_b, tok_b, "Ben")):
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level={level}",
            json={"player_token": tok, "display_name": name, **extra},
        )
        assert started.status_code == 200, started.text
        assert started.json().get("persistent_world")
    saved_b = store.get_player(tok_b)
    resume_b = saved_b["resume_code"]
    world_b = saved_b["world_id"]
    body_b = main_module._sessions[sid_b]["members"][0]["body"]
    inv_b = main_module._sessions[sid_b]["members"][0]["inventory"]
    room = pw.room_entry_for(sid_b)
    room["session"].current_objects[inv_b]["state"] = '["victory relic"]'
    room["session"].current_states[inv_b] = '["victory relic"]'
    pw.save_player_from_room(sid_b, main_module._sessions[sid_b], store=store)
    player_sprites._save_player_sprite(tok_b, "old-knight", "an old knight")
    assert player_sprites.saved_player_sprite(tok_b)

    monkeypatch.setattr(
        TurnOrchestrator, "_get_mock_turn_response", _win_response(TurnOrchestrator._get_mock_turn_response, body_b)
    )
    first = await client.post(f"/sessions/{sid_a}/command?use_mock=true", json={"command": "wait"})
    assert first.status_code == 200, first.text
    second = await client.post(f"/sessions/{sid_b}/command?use_mock=true", json={"command": "wait"})
    assert second.status_code == 200, second.text

    won = main_module._sessions[sid_b]
    assert won.get("run_ended") is True
    assert won.get("run_won") is True
    assert not won.get("run_lost")
    won_state = (await client.get(f"/sessions/{sid_b}/state")).json()
    assert won_state["has_ended"] is True
    assert won_state["has_won"] is True
    assert not won_state.get("has_lost")

    # The winner no longer counts toward the room's tick, and the other player plays on.
    assert not main_module._sessions[sid_a].get("run_ended")
    connected = {m.get("member_id") for m in main_module._mp_connected(sid_a, main_module._sessions[sid_a])}
    assert won["members"][0]["member_id"] not in connected
    living = (await client.get(f"/sessions/{sid_a}/state")).json()
    assert living["has_ended"] is False
    assert "Ben" not in {m.get("name") for m in living.get("members") or []}
    assert body_b not in (pw.room_entry_for(sid_a) or {})["session"].current_objects

    # The saved character is reset to the realm's entry room, keeping identity and shard.
    reset = store.get_player(tok_b)
    assert reset["resume_code"] == resume_b
    assert reset["world_id"] == world_b
    assert reset["display_name"] == "Ben"
    assert reset.get("current_room") == entry_room
    assert not (reset.get("body_state") or "")
    assert "victory relic" not in str(reset.get("inventory") or "")
    assert player_sprites.player_sprite_regen_pending(tok_b)

    # Closing the ended session must not write the winning body back.
    await client.post(f"/sessions/{sid_b}/close")
    assert store.get_player(tok_b).get("current_room") == entry_room
    assert "victory relic" not in str(store.get_player(tok_b).get("inventory") or "")

    later = await client.post(f"/sessions/{sid_a}/command?use_mock=true", json={"command": "look around"})
    assert later.status_code == 200, later.text
    assert later.json()["has_ended"] is False

    sid_new = (await client.post("/sessions", json={"player_token": tok_b, "display_name": "Ben"})).json()["session_id"]
    restarted = await client.post(
        f"/sessions/{sid_new}/start?use_mock=true&starting_level={level}",
        json={"player_token": tok_b, "resume_code": resume_b, "display_name": "Ben"},
    )
    assert restarted.status_code == 200, restarted.text
    fresh = restarted.json()
    assert fresh["level_name"] == entry_room
    assert fresh.get("has_ended") is False
    fresh_inv = main_module._sessions[sid_new]["members"][0]["inventory"]
    assert "victory relic" not in str((fresh.get("objects") or {}).get(fresh_inv, {}).get("state") or "")


@pytest.mark.asyncio
async def test_persistent_win_resets_character_in_oakhaven(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await _win_and_restart(
            client, monkeypatch, level="10_oakhaven_square", entry_room="10_oakhaven_square", tag="win-oak"
        )


@pytest.mark.asyncio
async def test_persistent_win_resets_character_in_prompt_warrior(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        await _win_and_restart(
            client, monkeypatch, level="prompt_warrior_exit", entry_room="00_prompt_warrior", tag="win-pw", world="win-pw-shared"
        )
