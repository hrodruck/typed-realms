"""Playing together: members, the server-owned clock and per-member delivery (core.api.multiplayer)."""

import asyncio
import copy

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.api import multiplayer as mp
from core.api.behaviors_moderation import ModerationResult
from core.engine.orchestrator import full_grid_problem
from core.main import app


@pytest.fixture(autouse=True)
def _no_real_models(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setenv("TICK_SPECULATE", "off")
    monkeypatch.setattr(mp, "MERGE_WINDOW_SEC", 30.0)  # timer ticks only where a test asks for them


async def _ok_moderation(behaviors):
    return ModerationResult(approved=True, reason="")


def _client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _started(client, level="01_treasure_dungeon"):
    created = (await client.post("/sessions")).json()
    sid = created["session_id"]
    host = {"X-Member-Id": created["member_id"]}
    r = await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level={level}", headers=host)
    assert r.status_code == 200, r.text
    return sid, host


async def _joined(client, sid, name="Bo"):
    r = await client.post(f"/sessions/{sid}/join", json={"name": name})
    assert r.status_code == 200, r.text
    return {"X-Member-Id": r.json()["member_id"]}, r.json()


async def _cmd(client, sid, headers, text, **extra):
    r = await client.post(f"/sessions/{sid}/command?use_mock=true", json={"command": text, **extra}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def _version(sid):
    return main_module._sessions[sid]["world_version"]


@pytest.mark.asyncio
async def test_join_returns_a_member_and_the_cap_holds():
    async with _client() as client:
        sid, host = await _started(client)
        guest, out = await _joined(client, sid)
        assert out["body"] == "PlayerBody2" and out["name"] == "Bo"
        assert out["state"]["multiplayer"] is True
        r = await client.post(f"/sessions/{sid}/join", json={"name": "Cy"})
        assert r.status_code == 409
        state = (await client.get(f"/sessions/{sid}/state", headers=guest)).json()
        assert [m["name"] for m in state["members"]] == ["Player 1", "Bo"]
        assert state["you"]["name"] == "Bo"
        assert (await client.get(f"/sessions/{sid}/state", headers={"X-Member-Id": "nobody"})).status_code == 403
        assert (await client.post("/sessions/no-such-session/join", json={"name": "Z"})).status_code == 404


@pytest.mark.asyncio
async def test_single_player_is_unchanged_without_a_member_header():
    async with _client() as client:
        created = (await client.post("/sessions")).json()
        assert created["member_id"]
        sid = created["session_id"]
        assert (await client.post(f"/sessions/{sid}/start?use_mock=true")).status_code == 200
        v = _version(sid)
        state = await _cmd(client, sid, None, "look around")
        assert state["world_version"] == v + 1
        assert state["multiplayer"] is False and not state["queued"]
        assert len(state["members"]) == 1
        assert main_module._sessions[sid]["orchestrator"].session.multiplayer_section == ""


@pytest.mark.asyncio
async def test_both_commands_merge_into_one_tick():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        v = _version(sid)
        first = await _cmd(client, sid, host, "open the chest")
        assert first["queued"] is True and first["waiting_for"] == ["Bo"]
        assert first["pending"] == ["Player 1"]
        assert _version(sid) == v
        second = await _cmd(client, sid, guest, "light the torch")
        assert second["world_version"] == v + 1 and not second["queued"]
        action = main_module._sessions[sid]["mp_last_action"]
        assert action.splitlines()[:2] == ["Player 1 (PlayerBody): open the chest", "Bo (PlayerBody2): light the torch"]
        host_state = (await client.get(f"/sessions/{sid}/state", headers=host)).json()
        assert host_state["world_version"] == second["world_version"]
        assert host_state["pending"] == []


@pytest.mark.asyncio
async def test_merge_window_expiry_plays_with_wait(monkeypatch):
    monkeypatch.setattr(mp, "MERGE_WINDOW_SEC", 0.2)
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        v = _version(sid)
        await _cmd(client, sid, host, "search the walls")
        for _ in range(40):
            await asyncio.sleep(0.05)
            if _version(sid) > v:
                break
        assert _version(sid) == v + 1
        assert "Bo (PlayerBody2): wait" in main_module._sessions[sid]["mp_last_action"]
        assert "Player 1 (PlayerBody): search the walls" in main_module._sessions[sid]["mp_last_action"]


@pytest.mark.asyncio
async def test_continue_chain_never_ticks_in_multiplayer():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        main_module._sessions[sid]["chain_pending"] = "keep walking"
        v = _version(sid)
        for headers in (host, guest):
            state = await _cmd(client, sid, headers, "keep walking", continue_chain=True)
            assert state["world_version"] == v
        assert _version(sid) == v
        hold = await client.post(f"/sessions/{sid}/chain/hold", json={"action": "pause"}, headers=host)
        assert hold.status_code in (200, 404, 422)
        main_module._mp_disarm(sid)


@pytest.mark.asyncio
async def test_each_member_gets_the_ticks_they_missed():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        v = _version(sid)
        for i in range(2):  # two server ticks (as the merge window would play them)
            main_module._sessions[sid]["mp_pending"] = {}
            main_module._sessions[sid].setdefault("mp_pending", {})["x"] = "wait"
            await main_module._mp_tick(sid, None, True)
        assert _version(sid) == v + 2
        g = (await client.get(f"/sessions/{sid}/state", headers=guest)).json()
        assert g["world_version"] == v + 2 and len(g["missed_ticks"]) == 1
        again = (await client.get(f"/sessions/{sid}/state", headers=guest)).json()
        assert again["missed_ticks"] == []  # delivered once
        h = (await client.get(f"/sessions/{sid}/state", headers=host)).json()
        assert len(h["missed_ticks"]) == 1  # the host's copy is separate


@pytest.mark.asyncio
async def test_join_note_reaches_one_prompt_and_rules_follow_the_party():
    async with _client() as client:
        sid, host = await _started(client)
        session = main_module._sessions[sid]["orchestrator"].session
        assert "Multiplayer" not in session.build_turn_prompt("look")
        guest, _ = await _joined(client, sid)
        prompt = session.build_turn_prompt("look")
        assert prompt.count("has joined as PlayerBody2") == 1
        assert "Multiplayer" in prompt and "Inventory2" in prompt
        assert "in the third person, naming each player by name" in prompt
        await _cmd(client, sid, host, "look")
        await _cmd(client, sid, guest, "look")
        prompt = session.build_turn_prompt("look")
        assert "has joined as PlayerBody2" not in prompt
        assert "Multiplayer" in prompt


def test_player_body2_passes_the_arrival_grid_check():
    objects = {"Floor": {}, "PlayerBody": {}, "PlayerBody2": {}, "Inventory": {}, "Inventory2": {}}
    grid = [["Floor;PlayerBody", "Floor;PlayerBody2"], ["Floor", "Floor"]]
    assert full_grid_problem(grid, objects, 2, 2) == ""


@pytest.mark.asyncio
async def test_edit_bases_are_per_member_and_a_stale_member_gets_409(monkeypatch):
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        host_snap = (await client.get(f"/sessions/{sid}/level-snapshot", headers=host)).json()
        guest_snap = (await client.get(f"/sessions/{sid}/level-snapshot", headers=guest)).json()
        name = next(k for k, v in host_snap["Objects"].items()
                    if not k.startswith("PlayerBody") and isinstance(v, dict) and "state" in v)
        # The guest cannot save with the host's base.
        stolen = {**copy.deepcopy(host_snap), "mode": "live"}
        stolen["Objects"][name]["state"] = "guest edit"
        assert (await client.post(f"/sessions/{sid}/level/apply", json=stolen, headers=guest)).status_code == 409
        body = {**copy.deepcopy(host_snap), "mode": "live"}
        body["Objects"][name]["state"] = "edited by the host"
        r = await client.post(f"/sessions/{sid}/level/apply", json=body, headers=host)
        assert r.status_code == 200, r.text
        assert r.json()["last_edit"]["by"] == "Player 1"
        stale = {**copy.deepcopy(guest_snap), "mode": "live"}
        stale["Objects"][name]["state"] = "guest edit"
        r = await client.post(f"/sessions/{sid}/level/apply", json=stale, headers=guest)
        assert r.status_code == 409
        assert r.json()["detail"] == "Player 1 just edited the scene; press Load Current."
        state = (await client.get(f"/sessions/{sid}/state", headers=guest)).json()
        assert state["last_edit"]["by"] == "Player 1" and state["last_edit"]["edit_version"] == state["edit_version"]
        # After Load Current the guest may edit too.
        fresh = (await client.get(f"/sessions/{sid}/level-snapshot", headers=guest)).json()
        fresh = {**fresh, "mode": "live"}
        fresh["Objects"][name]["state"] = "guest edit"
        r = await client.post(f"/sessions/{sid}/level/apply", json=fresh, headers=guest)
        assert r.status_code == 200, r.text
        assert (await client.get(f"/sessions/{sid}/state", headers=host)).json()["last_edit"]["by"] == "Bo"


@pytest.mark.asyncio
async def test_guest_close_only_leaves_and_live_clock_is_server_driven(monkeypatch):
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        r = await client.post(f"/sessions/{sid}/close", headers=guest)
        assert r.status_code == 200 and sid in main_module._sessions
        # A tick that leaves a pending chain arms the server's own next tick.
        entry = main_module._sessions[sid]
        entry["chain_pending"] = "keep walking"
        entry["mp_pending"] = {}
        state = await main_module._mp_tick(sid, None, True)
        if state is not None and state.pending_actions:
            assert sid in main_module._mp_timers
        main_module._mp_disarm(sid)
        assert sid not in main_module._mp_timers


def test_template_is_live_clock():
    import json
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    for path in (root / "python/levels/99_level_template.json", root / "thin_godot/data/level_template.json"):
        level = json.loads(path.read_text(encoding="utf-8"))
        assert level["LiveClock"] is True and level["MaxTicks"] == 30



# ---------------------------------------------------------------- presence


def _forget_presence(sid):
    main_module._client_seen[sid] = {k: v - 3600 for k, v in main_module._client_seen.get(sid, {"host": 0}).items()}


@pytest.mark.asyncio
async def test_requests_record_presence_per_member():
    async with _client() as client:
        sid, host = await _started(client)
        guest, out = await _joined(client, sid)
        main_module._client_seen.pop(sid, None)
        await client.get(f"/sessions/{sid}/state", headers=guest)
        assert set(main_module._client_seen[sid]) == {guest["X-Member-Id"]}
        assert (await client.get(f"/sessions/{sid}/presence", headers=host)).status_code == 200
        assert host["X-Member-Id"] in main_module._client_seen[sid]
        await client.get(f"/sessions/{sid}/state", headers={"X-Member-Id": "stranger"})
        assert "stranger" not in main_module._client_seen[sid]


@pytest.mark.asyncio
async def test_server_clock_pauses_without_players_and_resumes_without_catch_up(monkeypatch):
    monkeypatch.setattr(mp, "MERGE_WINDOW_SEC", 0.1)
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        v = _version(sid)
        main_module._sessions[sid]["mp_pending"] = {host["X-Member-Id"]: "wave"}
        _forget_presence(sid)  # both tabs closed while the merge window runs
        main_module._mp_arm(sid, 0.05)
        await asyncio.sleep(0.5)
        assert _version(sid) == v and sid in main_module._mp_paused
        assert main_module._sessions[sid]["mp_pending"]  # the command still waits
        await client.get(f"/sessions/{sid}/state", headers=guest)  # a player comes back
        assert sid not in main_module._mp_paused
        for _ in range(40):
            await asyncio.sleep(0.05)
            if _version(sid) > v:
                break
        await asyncio.sleep(0.3)
        assert _version(sid) == v + 1  # one tick, no catch-up
        main_module._mp_disarm(sid)


@pytest.mark.asyncio
async def test_background_tick_stops_when_the_tab_is_gone(monkeypatch):
    played = []

    async def fake_play_tick(session_id, entry, body, use_mock, log_kind="tick", speculate=True):
        played.append(log_kind)
        return await real_state(session_id, entry)

    async def real_state(session_id, entry):
        return await main_module._current_render_state(session_id, entry)

    async with _client() as client:
        created = (await client.post("/sessions")).json()
        sid = created["session_id"]
        assert (await client.post(f"/sessions/{sid}/start?use_mock=true")).status_code == 200
        monkeypatch.setattr(main_module, "_play_tick", fake_play_tick)
        entry = main_module._sessions[sid]
        entry["chain_pending"] = "keep walking"
        for seen_recently, expected in ((False, 0), (True, 1)):
            if not seen_recently:
                _forget_presence(sid)
            else:
                await client.get(f"/sessions/{sid}/presence")
            watch = main_module._ChainWatch()
            main_module._chain_watch[sid] = watch
            await main_module._background_tick(sid, watch, 0)
            assert len(played) == expected
        main_module._forget_background_chain(sid)


@pytest.mark.asyncio
async def test_server_driven_ticks_do_not_refresh_the_idle_ttl():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        entry = main_module._sessions[sid]
        entry["last_activity"] = 123.0
        entry["mp_pending"] = {"x": "wait"}
        v = _version(sid)
        await main_module._mp_tick(sid, None, True)
        assert _version(sid) == v + 1
        assert entry["last_activity"] == 123.0
        await client.get(f"/sessions/{sid}/presence")
        assert entry["last_activity"] == 123.0  # the heartbeat alone does not keep a session alive



@pytest.mark.asyncio
async def test_live_edit_adding_a_grid_object_shows_in_the_running_room(monkeypatch):
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        snap = (await client.get(f"/sessions/{sid}/level-snapshot", headers=guest)).json()
        body = {**copy.deepcopy(snap), "mode": "live"}
        body["Objects"]["Lantern"] = {"z_index": 150, "in_grid": True, "state": "lit",
                                      "sprite_description": "a small brass lantern, glowing"}
        placed = None
        for y, row in enumerate(body["Grid"]):
            for x, cell in enumerate(row):
                if placed is None and "PlayerBody" not in cell:
                    body["Grid"][y][x] = cell + ";Lantern"
                    placed = (y, x)
        r = await client.post(f"/sessions/{sid}/level/apply", json=body, headers=guest)
        assert r.status_code == 200, r.text
        assert "added object Lantern" in r.json()["applied"]
        for headers in (host, guest):
            state = (await client.get(f"/sessions/{sid}/state", headers=headers)).json()
            assert "Lantern" in state["objects"]
            assert "Lantern" in state["grid"][placed[0]][placed[1]].split(";")
        session = main_module._sessions[sid]["orchestrator"].session
        assert "Lantern" in session.designer_note
        await _cmd(client, sid, host, "look at the lantern")
        await _cmd(client, sid, guest, "look around")
        state = (await client.get(f"/sessions/{sid}/state", headers=host)).json()
        assert "Lantern" in state["grid"][placed[0]][placed[1]].split(";")  # still there after the next tick
