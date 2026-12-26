"""Shared-world runtime: per-player transitions and custom-level isolation."""

from __future__ import annotations

import copy

import pytest
from httpx import ASGITransport, AsyncClient

from core.api import persistent_runtime as pw
from core.engine import GameSession, TurnOrchestrator
from core.levels import LevelRepository
from core.main import app
from core.persistence.world_store import get_world_store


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
async def test_join_rejected_for_persistent_oakhaven_but_works_for_standard_session(monkeypatch):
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
        blocked = await client.post(f"/sessions/{sid}/join", json={"name": "Guest"})
        assert blocked.status_code == 409
        assert blocked.json()["detail"] == (
            "This realm is a shared persistent world. Open the realm directly instead of using a join link."
        )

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
