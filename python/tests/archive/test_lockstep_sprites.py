import pytest
from fastapi.testclient import TestClient

import core.main as main_module
from core.api import render_adapter
from core.sprites.sprite_manager import _sprite_style


@pytest.fixture
def sprite_client(monkeypatch):
    class FakeSprites:
        def ensure(self, object_name, description, fill_cell=False):
            pass

        async def adopt_cached_descriptions(self, objects):
            pass

        async def get_bytes(self, object_name, description, size=64, fill_cell=False):
            return f"{object_name}|{description}|{size}|{fill_cell}|{_sprite_style.get()}".encode()

    sprites = FakeSprites()
    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", None)
    monkeypatch.setattr(main_module, "get_sprite_manager", lambda: sprites)
    monkeypatch.setattr(render_adapter, "get_sprite_manager", lambda: sprites)
    return TestClient(main_module.app)


def _start(client, level):
    created = client.post("/sessions", json={}).json()
    sid = created["session_id"]
    headers = {"X-Member-Id": created["member_id"]}
    response = client.post(
        f"/sessions/{sid}/start",
        params={"starting_level": level, "use_mock": "true"},
        headers=headers,
    )
    assert response.status_code == 200
    return sid, headers, response.json()


def _close(client, sid, headers):
    entry = main_module._sessions.get(sid)
    if entry is not None:
        entry["members"] = entry["members"][:1]
    client.post(f"/sessions/{sid}/close", headers=headers)


def test_lockstep_sprites_follow_each_players_room(sprite_client):
    client = sprite_client
    sid, headers, state = _start(client, "13_lockstep")
    try:
        entry = main_module._sessions[sid]
        world = entry["lockstep_runner"].world
        initial = world.rooms["13_lockstep"]
        assert set(state["sprite_urls"]) == {
            name for name, obj in state["objects"].items() if obj.get("sprite_description")
        }
        for name, url in state["sprite_urls"].items():
            obj = initial.board.objects[name]
            for size in (64, 256):
                response = client.get(f"/sessions/{sid}/sprites/{name}/{size}", headers=headers)
                assert response.status_code == 200, response.text
                expected = (
                    f"{name}|{obj['sprite_description']}|{size}|"
                    f"{bool(obj.get('fill_cell', False))}|{initial.level_data['SpriteStyle'].strip()}"
                )
                assert response.content == expected.encode()
        assert client.get(f"/sessions/{sid}/sprites/Inventory/64", headers=headers).status_code == 404

        west = world._load_room("lockstep_west")
        west.level_data = {**west.level_data, "SpriteStyle": "another room style"}
        host_body = entry["members"][0]["body"]
        assert world.change_room(host_body, "lockstep_west")
        cot = west.board.objects["Cot"]
        response = client.get(f"/sessions/{sid}/sprites/Cot/64", headers=headers)
        assert response.status_code == 200
        assert response.content == f"Cot|{cot['sprite_description']}|64|False|another room style".encode()
        assert client.get(f"/sessions/{sid}/sprites/Rat/64", headers=headers).status_code == 404

        # Another player still sees the sprites of their own room.
        entry["members"].append({"member_id": "guest", "name": "Guest", "body": "GuestBody", "host": False})
        initial.board.objects["GuestBody"] = {"state": "", "sprite_description": ""}
        world.actor_room["GuestBody"] = "13_lockstep"
        response = client.get(f"/sessions/{sid}/sprites/Cot/64", headers={"X-Member-Id": "guest"})
        assert response.status_code == 200
        assert initial.board.objects["Cot"]["sprite_description"].encode() in response.content
        assert client.get(
            f"/sessions/{sid}/sprites/Cot/64", headers={"X-Member-Id": "unknown"}
        ).status_code == 403
    finally:
        _close(client, sid, headers)


def test_standard_realm_sprites_still_served(sprite_client):
    client = sprite_client
    sid, headers, state = _start(client, "00_one_tool")
    try:
        entry = main_module._sessions[sid]
        level = entry["orchestrator"].session.current_level_template()
        response = client.get(state["sprite_urls"]["Floor"], headers=headers)
        assert response.status_code == 200
        floor = state["objects"]["Floor"]["sprite_description"]
        assert response.content == f"Floor|{floor}|64|True|{level['SpriteStyle'].strip()}".encode()
    finally:
        _close(client, sid, headers)
