"""Playing together: members, the server-owned clock and per-member delivery (core.api.multiplayer)."""

import asyncio
import time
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
        assert out["body"] == "Bo" and out["name"] == "Bo"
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
        _give_body(sid, "Bo")  # Bo is in the room: the early tick waits for Bo
        main_module._mp_arm(sid, 20.0)  # a countdown is running: the tick waits for Bo until it ends
        v = _version(sid)
        first = await _cmd(client, sid, host, "open the chest")
        assert first["queued"] is True and first["waiting_for"] == ["Bo"]
        assert first["pending"] == ["Player 1"]
        assert _version(sid) == v
        second = await _cmd(client, sid, guest, "light the torch")
        assert second["world_version"] == v + 1 and not second["queued"]
        action = main_module._sessions[sid]["mp_last_action"]
        assert action.splitlines()[:2] == ["Player 1 (PlayerBody): open the chest", "Bo (Bo): light the torch"]
        host_state = (await client.get(f"/sessions/{sid}/state", headers=host)).json()
        assert host_state["world_version"] == second["world_version"]
        assert host_state["pending"] == []


@pytest.mark.asyncio
async def test_with_no_countdown_a_command_plays_right_away_with_wait_for_the_others():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        main_module._mp_disarm(sid)  # no countdown running
        v = _version(sid)
        await _cmd(client, sid, host, "search the walls")  # Bo has not sent anything: no fixed wait either
        assert _version(sid) == v + 1
        assert "Bo (Bo): wait" in main_module._sessions[sid]["mp_last_action"]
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
        # No catch-up replay any more: each member gets the current state at once.
        # No catch-up replay: missed_ticks carry only the earlier tick's debug data, no state.
        assert g["world_version"] == v + 2
        assert len(g["missed_ticks"]) == 1 and set(g["missed_ticks"][0]) == {"turn_number", "debug"}
        h = (await client.get(f"/sessions/{sid}/state", headers=host)).json()
        assert h["world_version"] == v + 2
        assert len(h["missed_ticks"]) == 1 and set(h["missed_ticks"][0]) == {"turn_number", "debug"}


@pytest.mark.asyncio
async def test_join_note_reaches_one_prompt_and_rules_follow_the_party():
    async with _client() as client:
        sid, host = await _started(client)
        session = main_module._sessions[sid]["orchestrator"].session
        assert "Multiplayer" not in session.build_turn_prompt("look")
        guest, _ = await _joined(client, sid)
        prompt = session.build_turn_prompt("look")
        assert prompt.count("Bo joins.") == 1
        assert "Name each new player's body after that player, using only letters, numbers and underscores" in prompt
        assert "Multiplayer" in prompt and "Bo_Inventory" in prompt
        assert "in the third person, naming each player by name" in prompt
        assert "Create their body Bo with exactly this state:" in prompt and "ControlledBy: Bo." in prompt
        await _cmd(client, sid, host, "look")  # the mock model does not add Bo: the note is issued again
        assert session.build_turn_prompt("look").count("Bo joins.") == 1
        _give_body(sid, "Bo")
        await _cmd(client, sid, host, "look")
        await _cmd(client, sid, guest, "look")
        prompt = session.build_turn_prompt("look")
        assert "Bo joins." not in prompt
        assert "Multiplayer" in prompt


def test_player_body2_passes_the_arrival_grid_check():
    objects = {"Floor": {}, "PlayerBody": {}, "PlayerBody2": {}, "Inventory": {}, "Inventory2": {}}
    grid = [["Floor;PlayerBody", "Floor;PlayerBody2"], ["Floor", "Floor"]]
    assert full_grid_problem(grid, objects, 2, 2) == ""


def test_arrival_grid_check_finds_bodies_by_controlled_by_not_by_name():
    objects = {"Floor": {}, "Ana": {"state": "warrior; ControlledBy: Ana"}, "Bo": {"state": "ControlledBy: Bo"},
               "Rat": {"state": "alive"}}
    ok = [["Floor;Ana", "Floor;Bo"], ["Floor;Rat", "Floor"]]
    assert full_grid_problem(ok, objects, 2, 2) == ""
    assert "Bo must appear exactly once" in full_grid_problem([["Floor;Ana", "Floor"], ["Floor", "Floor"]], objects, 2, 2)
    off_grid = {**objects, "Bo": {"state": "ControlledBy: Bo", "in_grid": False}}
    assert full_grid_problem([["Floor;Ana", "Floor"], ["Floor", "Floor"]], off_grid, 2, 2) == ""


def test_catch_up_note_is_recognised_by_the_shared_helper():
    from core.engine.session import is_room_gap_note, room_gap_note
    assert is_room_gap_note(room_gap_note(600)) and not is_room_gap_note("Bo joins.")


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


def _forget_presence(sid, gone=None):
    gone = gone or main_module.MP_PRESENCE_SEC + 1  # by default: long enough to pause, not to leave
    main_module._client_seen[sid] = {k: v - gone for k, v in main_module._client_seen.get(sid, {"host": 0}).items()}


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
                _forget_presence(sid, 3600)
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



# ---------------------------------------------------------------- One Tool playtest batch


def _move_body(session, body, to):
    """Simulate play moving a body (as a tick would)."""
    for y, row in enumerate(session.current_grid):
        for x, cell in enumerate(row):
            toks = [t for t in cell.split(";") if t and t != body]
            session.current_grid[y][x] = ";".join(toks)
    y, x = to
    session.current_grid[y][x] = session.current_grid[y][x] + ";" + body


def _free_cell(session, avoid=()):
    for y, row in enumerate(session.current_grid):
        for x, cell in enumerate(row):
            toks = cell.split(";")
            if (y, x) not in avoid and toks and toks[0] == "Floor" and len(toks) == 1:
                return (y, x)
    raise AssertionError("no free floor")


def _cells_of(grid, key):
    return [(y, x) for y, row in enumerate(grid) for x, c in enumerate(row) if key in c.split(";")]


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["assistant", "editor_live"])
async def test_edit_during_play_merges_and_the_mover_keeps_their_new_position(monkeypatch, how):
    """Repro of the playtest bug: an edit while both players play replaced the room ('replaced the
    scene with ...') and a player who had just moved snapped back."""
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    async with _client() as client:
        sid, host = await _started(client, level="00_one_tool")
        guest, _ = await _joined(client, sid)
        snap = (await client.get(f"/sessions/{sid}/level-snapshot", headers=guest)).json()
        session = main_module._sessions[sid]["orchestrator"].session
        start = _cells_of(session.current_grid, "PlayerBody")[0]
        moved_to = _free_cell(session, avoid={start})
        _move_body(session, "PlayerBody", moved_to)  # the host moves while the guest edits
        body = copy.deepcopy(snap)
        for k in ("base_id", "edit_version"):
            body.pop(k, None)
        name = next(k for k, v in body["Objects"].items()
                    if k not in ("PlayerBody", "Floor") and isinstance(v, dict) and "state" in v)
        body["Objects"][name]["state"] = "edited during play"
        if how == "editor_live":
            body["mode"] = "live"
            body["base_id"] = snap["base_id"]
        r = await client.post(f"/sessions/{sid}/level/apply", json=body, headers=guest)
        assert r.status_code == 200, r.text
        out = r.json()
        assert out["mode"] == "live"
        assert "replaced" not in out["last_edit"]["summary"]
        assert out["last_edit"]["by"] == "Bo"
        assert _cells_of(session.current_grid, "PlayerBody") == [moved_to]
        assert session.current_objects[name]["state"] == "edited during play"


@pytest.mark.asyncio
async def test_single_player_replace_path_is_unchanged(monkeypatch):
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    async with _client() as client:
        sid, host = await _started(client, level="00_one_tool")
        snap = (await client.get(f"/sessions/{sid}/level-snapshot", headers=host)).json()
        for k in ("base_id", "edit_version"):
            snap.pop(k, None)
        r = await client.post(f"/sessions/{sid}/level/apply", json=snap, headers=host)
        assert r.status_code == 200 and r.json()["mode"] == "replace"


@pytest.mark.asyncio
async def test_tick_fires_when_every_connected_player_sent_and_ignores_gone_ones():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        v = _version(sid)
        main_module._client_seen[sid][guest["X-Member-Id"]] -= main_module.MP_PRESENCE_SEC + 1
        state = await _cmd(client, sid, host, "look")
        assert not state["queued"] and state["world_version"] == v + 1


@pytest.mark.asyncio
async def test_a_command_never_shortens_the_typing_window_and_states_carry_the_deadline():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        _give_body(sid, "Bo")  # Bo is in the room: the early tick waits for Bo
        main_module._mp_arm(sid, 20.0)  # the typing window the model gave after the last tick
        deadline = main_module._mp_deadlines[main_module._clock_key(sid)[0]]
        state = await _cmd(client, sid, host, "look")
        assert state["queued"] and main_module._mp_deadlines[main_module._clock_key(sid)[0]] == deadline
        g = (await client.get(f"/sessions/{sid}/state", headers=guest)).json()
        assert g["tick_deadline_ms"] == int(deadline * 1000)
        assert 15000 < g["tick_deadline_ms"] - g["server_time_ms"] <= 20000
        main_module._mp_disarm(sid)
        g = (await client.get(f"/sessions/{sid}/state", headers=guest)).json()
        assert g["tick_deadline_ms"] == 0


def test_body_names_follow_the_player_and_stay_unique():
    assert mp.body_name_for("Bo Smith") == "Bo_Smith"
    assert mp.body_name_for("Rato!", {"Rato"}) == "Rato_2"
    assert mp.body_name_for("123") == "Player_123"
    assert mp.body_name_for("PlayerBody") == "Player_PlayerBody"
    entry = {}
    mp.ensure_members(entry)
    m = mp.add_member(entry, "Wall", {"Wall", "Floor"})
    assert m["body"] == "Wall_2" and m["inventory"] == "Wall_2_Inventory"
    pending = {"members": [
        {"member_id": "h", "name": "Ann-1", "body": "PlayerBody", "inventory": "Inventory",
         "host": True, "rename": {"body": "Ann1", "inventory": "Ann1_Inventory"}},
    ]}
    guest = mp.add_member(pending, "Ann1", {"PlayerBody", "Inventory"})
    assert guest["body"] != "Ann1"
    reserved = mp.reserved_object_names(set(), pending["members"], [{"body": "Cy", "inventory": "Cy_Inventory"}])
    assert "Ann1" in reserved and "Cy" in reserved


@pytest.mark.asyncio
async def test_leaving_frees_the_slot_notes_the_model_and_rejoin_works():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        session = main_module._sessions[sid]["orchestrator"].session
        r = await client.post(f"/sessions/{sid}/close", headers=guest)
        assert r.json() == {"closed": False}
        assert "Bo has left. Mention it and remove Bo." in session.build_turn_prompt("look")
        assert len(main_module._sessions[sid]["members"]) == 1
        assert session.multiplayer_section != ""  # once shared, the run keeps naming players
        guest2, out = await _joined(client, sid, name="Bo")
        assert out["name"] == "Bo"
        # A guest whose tab is gone (no requests for MP_LEAVE_SEC) leaves on the next poll.
        main_module._client_seen[sid][guest2["X-Member-Id"]] -= main_module.MP_LEAVE_SEC + 1
        h = (await client.get(f"/sessions/{sid}/state", headers=host)).json()
        assert [m["name"] for m in h["members"]] == ["Player 1"]
        assert (await client.get(f"/sessions/{sid}/state", headers=guest2)).status_code == 403
        await _joined(client, sid, name="Cy")  # the slot is free again


def test_turn_order_rule_and_stable_command_order():
    rules = mp.multiplayer_rules([{"name": "Ana", "body": "PlayerBody", "inventory": "Inventory"},
                                  {"name": "Bo", "body": "Bo", "inventory": "Bo_Inventory"}])
    assert "use the first RandomData number to choose who acts first" in rules
    assert "Resolve each player's action fully before the next one." in rules
    assert "both player bodies go to the next room together" in rules
    persistent = mp.multiplayer_rules(
        [{"name": "Ana", "body": "Player_1", "inventory": "Inventory"},
         {"name": "Bo", "body": "Bo", "inventory": "Bo_Inventory"}],
        persistent=True,
    )
    assert "both player bodies go to the next room together" not in persistent
    assert "Report each leaving player as their own entry in `Transitions`" in persistent
    assert "Players may leave for different rooms, or the same room, in the same tick." in persistent
    members = [{"member_id": "a", "name": "Ana", "body": "PlayerBody"}, {"member_id": "b", "name": "Bo", "body": "Bo"}]
    text = mp.merged_command(members, {"b": "jump", "a": "run"})
    assert text.splitlines() == ["Ana (PlayerBody): run", "Bo (Bo): jump"]


def test_one_tool_rooms_speak_of_several_players():
    import json
    from pathlib import Path
    levels = Path(__file__).resolve().parents[1] / "levels"
    for name in ("00_one_tool", "one_tool_east", "one_tool_west", "one_tool_medusa", "one_tool_exit"):
        b = json.loads((levels / f"{name}.json").read_text(encoding="utf-8"))["Behaviors"]
        assert b["SeveralPlayers"] == "There may be several players. Every rule about the player applies to each player."
        assert "when they are in immediate danger" not in b["TypingWindow"]


# ---------------------------------------------------------------- batch 2: suggestions, rename, early tick


def _give_body(sid, name):
    """The model has added this player's body to the room (as the join tick would)."""
    session = main_module._sessions[sid]["orchestrator"].session
    session.current_objects[name] = {"state": "adventurer", "in_grid": True}


@pytest.mark.asyncio
async def test_early_tick_does_not_wait_for_a_player_who_has_no_body_yet():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        v = _version(sid)
        state = await _cmd(client, sid, host, "look")  # Bo is still joining: the host's command ticks
        assert not state["queued"] and state["world_version"] == v + 1
        _give_body(sid, "Bo")
        main_module._mp_arm(sid, 20.0)  # a countdown is running
        state = await _cmd(client, sid, host, "look again")  # now Bo counts: the tick waits for Bo
        assert state["queued"] and state["waiting_for"] == ["Bo"]
        state = await _cmd(client, sid, guest, "wave")
        assert not state["queued"]


@pytest.mark.asyncio
async def test_each_player_gets_their_own_suggestion_and_single_player_has_none():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        entry = main_module._sessions[sid]
        entry["chain_pending"] = "Player 1: open the chest\nBo (Bo): step to the door and knock"
        h = (await client.get(f"/sessions/{sid}/state", headers=host)).json()
        g = (await client.get(f"/sessions/{sid}/state", headers=guest)).json()
        assert h["suggestion"] == "open the chest" and g["suggestion"] == "step to the door and knock"
        entry["chain_pending"] = "walk to the door and open it"  # one shared line: nobody sees it as theirs
        h = (await client.get(f"/sessions/{sid}/state", headers=host)).json()
        assert h["suggestion"] == ""
    rules = mp.multiplayer_rules([{"name": "Ana", "body": "PlayerBody", "inventory": "Inventory"},
                                  {"name": "Bo", "body": "Bo", "inventory": "Bo_Inventory"}])
    assert "Under Next Actions, write each player's remaining steps on their own line" in rules
    assert mp.suggestion_for({"name": "Ana"}, "- Ana: dig\nBo: sit") == "dig"
    assert mp.suggestion_for({"name": "Bo"}, "Ana: dig") == ""


@pytest.mark.asyncio
async def test_a_guest_renaming_asks_the_model_to_rename_and_tracking_follows_once_it_did():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        _give_body(sid, "Bo")
        _give_body(sid, "Bo_Inventory")
        entry = main_module._sessions[sid]
        session = entry["orchestrator"].session
        r = await client.post(f"/sessions/{sid}/name", json={"name": "Cy"}, headers=guest)
        assert r.status_code == 200 and r.json()["name"] == "Cy"
        prompt = session.build_turn_prompt("look")
        assert "Bo is now called Cy. Rename their body and inventory to Cy." in prompt
        guest_member = next(m for m in entry["members"] if not m["host"])
        assert guest_member["body"] == "Bo"  # still tracked under the old name: the model has not renamed yet
        _give_body(sid, "Cy")
        _give_body(sid, "Cy_Inventory")
        main_module._mp_adopt_renames(entry)  # what the tick that carried the note does afterwards
        assert guest_member["body"] == "Cy" and guest_member["inventory"] == "Cy_Inventory"
        assert "Cy has left. Mention it and remove Cy." == mp.leave_note(guest_member["name"], guest_member["body"])
        # Same name again: nothing to tell the model
        before = list(session.prompt_notes)
        await client.post(f"/sessions/{sid}/name", json={"name": "Cy"}, headers=guest)
        assert session.prompt_notes == before


@pytest.mark.asyncio
async def test_renaming_the_host_keeps_playerbody_and_renaming_before_the_body_exists_fixes_the_join_note():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        entry = main_module._sessions[sid]
        session = entry["orchestrator"].session
        await client.post(f"/sessions/{sid}/name", json={"name": "Dee"}, headers=guest)  # body not in the room yet
        guest_member = next(m for m in entry["members"] if not m["host"])
        assert guest_member["body"] == "Dee"
        prompt = session.build_turn_prompt("look")
        assert "Dee joins." in prompt and "Bo joins." not in prompt and "is now called" not in prompt
        await client.post(f"/sessions/{sid}/name", json={"name": "Ana"}, headers=host)
        prompt = session.build_turn_prompt("look")
        assert "Player 1 is now called Ana. Rename their body and inventory to Ana." in prompt
        assert "Remove PlayerBody and Inventory entirely" in prompt


@pytest.mark.asyncio
async def test_an_edit_without_a_base_merges_against_the_last_copy_the_editor_got(monkeypatch):
    """Old cached clients send no base: a creature that moved before the editor loaded the room, and
    again afterwards, must not snap back to where the loaded copy had it."""
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    async with _client() as client:
        sid, host = await _started(client, level="00_one_tool")
        guest, _ = await _joined(client, sid)
        session = main_module._sessions[sid]["orchestrator"].session
        design = _cells_of(session.current_grid, "Rat")[0]
        first = _free_cell(session, avoid={design})
        _move_body(session, "Rat", first)  # play moved the rat before the editor loaded the room
        snap = (await client.get(f"/sessions/{sid}/level-snapshot", headers=guest)).json()
        second = _free_cell(session, avoid={design, first})
        _move_body(session, "Rat", second)  # and again while the editor was open
        body = copy.deepcopy(snap)
        for k in ("base_id", "edit_version"):
            body.pop(k, None)
        body["PlayerInstructions"] = "edited by an old client"
        r = await client.post(f"/sessions/{sid}/level/apply", json=body, headers=guest)
        assert r.status_code == 200, r.text
        assert r.json()["mode"] == "live"
        assert _cells_of(session.current_grid, "Rat") == [second]


# ---------------------------------------------------------------- batch 3


@pytest.mark.asyncio
async def test_live_clock_starts_when_the_game_loads_with_a_120s_opening_window():
    async with _client() as client:
        sid, host = await _started(client, level="00_one_tool")
        entry = main_module._sessions[sid]
        state = (await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level=00_one_tool", headers=host)).json()
        assert state["live_clock"] is True
        assert state["pending_actions"] == main_module.LIVE_CLOCK_WAIT
        assert state["reaction_window_ms"] == 120000
        assert entry["chain_pending"]
        # A restart of the same session no longer uses the opening window.
        entry["last_reaction_window_ms"] = 30000
        again = (await client.post(f"/sessions/{sid}/start?use_mock=true&starting_level=00_one_tool", headers=host)).json()
        assert again["reaction_window_ms"] == 30000
        # A level without a live clock does not start a clock on load.
        sid2, host2 = await _started(client, level="01_treasure_dungeon")
        s2 = (await client.get(f"/sessions/{sid2}/state", headers=host2)).json()
        assert s2["pending_actions"] == ""


@pytest.mark.asyncio
async def test_join_indicator_clears_when_the_model_used_another_body_name_and_stays_clear_after_rename():
    async with _client() as client:
        sid, host = await _started(client)
        guest, out = await _joined(client, sid, name="Rafa")
        assert out["state"]["you"]["in_room"] is False
        session = main_module._sessions[sid]["orchestrator"].session
        session.current_objects["Rafael_ adventurer"] = {"state": "adventurer; RigidBody"}
        g = (await client.get(f"/sessions/{sid}/state", headers=guest)).json()
        assert g["you"]["in_room"] is True
        # renamed later: still in the room
        session.current_objects.pop("Rafael_ adventurer")
        g = (await client.get(f"/sessions/{sid}/state", headers=guest)).json()
        assert g["you"]["in_room"] is True


@pytest.mark.asyncio
async def test_the_server_feeds_each_players_queued_steps_into_the_shared_tick():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        entry = main_module._sessions[sid]
        members = entry["members"]
        a, b = members[0]["member_id"], members[1]["member_id"]
        entry["mp_steps"] = mp.split_steps(members, f"{members[0]['name']}: walk north\n{members[1]['name']}: walk east")
        assert entry["mp_steps"] == {a: "walk north", b: "walk east"}
        steps = main_module._mp_steps_for_tick(entry, members, {a: "jump"})
        assert steps == {b: "walk east"}  # A's own command replaces A's queued steps
        text = mp.merged_command(members, {a: "jump"}, "", steps)
        assert text.splitlines() == [f"{members[0]['name']} ({members[0]['body']}): jump",
                                     f"{members[1]['name']} ({members[1]['body']}): walk east"]
        text = mp.merged_command(members, {}, "", main_module._mp_steps_for_tick(entry, members, {}))
        assert text.splitlines()[0].endswith(": walk north") and text.splitlines()[1].endswith(": walk east")



# ---------------------------------------------------------------- batch 4: ControlledBy, open notes, host role


def test_null_object_update_removes_the_object_everywhere():
    from core.parser.response_parser import ResponseParser
    level = {"objects": {"Bo": {"state": "a"}, "Bo_Inventory": {"state": "[]"}, "Floor": {}},
             "states": {"Bo": "a"}, "grid": [["Floor;Bo", "Floor"], ["Floor", "Floor"]]}
    out = ResponseParser().process_response_data(level, {"object_updates": {"Bo": None, "Bo_Inventory": None}})
    assert "Bo" not in out["current_objects"] and "Bo_Inventory" not in out["current_objects"]
    assert "Bo" not in out["current_states"]
    assert out["current_grid"][0][0] == "Floor"
    assert out["removed_objects"] == ["Bo", "Bo_Inventory"]


@pytest.mark.asyncio
async def test_bodies_carry_controlled_by_and_the_join_note_copies_the_level_start():
    async with _client() as client:
        sid, host = await _started(client, level="00_one_tool")
        session = main_module._sessions[sid]["orchestrator"].session
        assert mp.controlled_by(session.current_objects["PlayerBody"]["state"]) == "Player 1"
        await _joined(client, sid)
        prompt = session.build_turn_prompt("look")
        assert ("Create their body Bo with exactly this state: Healthy warrior (health 15/15); armored; "
                "ControlledBy: Bo. Create their inventory Bo_Inventory with exactly this state: [].") in prompt
        assert "An object is a player's body when its state says ControlledBy that player." in prompt
        # The model names the body differently: it is still found by ControlledBy.
        session.current_objects["BoTheBrave"] = {"state": "warrior; ControlledBy: Bo", "in_grid": True}
        await _cmd(client, sid, host, "look")
        assert main_module._sessions[sid]["members"][1]["body"] == "BoTheBrave"
        assert "Bo joins." not in session.build_turn_prompt("look")


@pytest.mark.asyncio
async def test_rename_note_stays_until_the_old_body_is_gone():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        session = main_module._sessions[sid]["orchestrator"].session
        session.current_objects["Bo"] = {"state": "a; ControlledBy: Bo", "in_grid": True}
        await client.post(f"/sessions/{sid}/name", json={"name": "Cy"}, headers=guest)
        session.current_objects["Cy"] = {"state": "a; ControlledBy: Cy", "in_grid": True}
        await _cmd(client, sid, host, "look")
        await _cmd(client, sid, guest, "look")  # the model made Cy but left Bo behind
        assert "Bo is now called Cy." in session.build_turn_prompt("look")
        session.current_objects.pop("Bo")
        await _cmd(client, sid, host, "look")
        await _cmd(client, sid, guest, "look")
        assert "Bo is now called Cy." not in session.build_turn_prompt("look")


@pytest.mark.asyncio
async def test_host_leaving_passes_the_role_and_the_session_stays_shared():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        entry = main_module._sessions[sid]
        r = await client.post(f"/sessions/{sid}/close", headers=host)
        assert r.json() == {"closed": False}
        assert [m["name"] for m in entry["members"]] == ["Bo"] and entry["members"][0]["host"]
        assert "Player 1 has left. Mention it and remove PlayerBody." \
            in entry["orchestrator"].session.build_turn_prompt("look")
        g = (await client.get(f"/sessions/{sid}/state", headers=guest)).json()
        assert g["multiplayer"] and g["you"]["host"]
        await _cmd(client, sid, guest, "look")  # the lone player still ticks; the leave note is issued again
        assert "Player 1 has left." in entry["orchestrator"].session.build_turn_prompt("look")
        r = await client.post(f"/sessions/{sid}/close", headers=guest)  # the last member: the session ends
        assert r.json() == {"closed": True} and sid not in main_module._sessions


@pytest.mark.asyncio
async def test_commands_sent_while_a_tick_plays_wait_for_the_next_deadline_not_for_a_merge_timer():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        _give_body(sid, "Bo")
        entry = main_module._sessions[sid]
        key = main_module._clock_key(sid)[0]
        v = _version(sid)
        deadline = main_module._mp_deadlines.get(key)
        entry["mp_playing"] = True  # a tick is loading
        await _cmd(client, sid, host, "look")
        state = await _cmd(client, sid, guest, "look")  # everybody has a command, but the tick is still playing
        assert state["queued"] and _version(sid) == v
        assert main_module._mp_deadlines.get(key) == deadline  # no new fixed timer was armed
        entry["mp_playing"] = False
        await _cmd(client, sid, guest, "look again")  # a command after loading finds everyone ready
        assert _version(sid) == v + 1


@pytest.mark.asyncio
async def test_join_hands_over_the_single_player_deadline():
    import time
    async with _client() as client:
        sid, host = await _started(client, level="00_one_tool")
        entry = main_module._sessions[sid]
        assert entry.get("chain_pending")
        entry["sp_deadline"] = time.time() + 40
        await _joined(client, sid)
        left = main_module._mp_deadlines[main_module._clock_key(sid)[0]] - time.time()
        assert 35 < left <= 40.5


@pytest.mark.asyncio
async def test_a_live_edit_sent_during_a_tick_is_applied_after_it(monkeypatch):
    monkeypatch.setattr("core.main.moderate_behaviors", _ok_moderation)
    async with _client() as client:
        sid, host = await _started(client)
        snap = (await client.get(f"/sessions/{sid}/level-snapshot", headers=host)).json()
        name = next(k for k, v in snap["Objects"].items()
                    if not k.startswith("PlayerBody") and isinstance(v, dict) and "state" in v)
        body = {**copy.deepcopy(snap), "mode": "live"}
        body["Objects"][name]["state"] = "edited mid-tick"
        lock = main_module._turn_lock(sid)
        await lock.acquire()  # a tick in flight
        task = asyncio.create_task(client.post(f"/sessions/{sid}/level/apply", json=body, headers=host))
        await asyncio.sleep(0.3)
        assert not task.done()
        lock.release()
        r = await task
        assert r.status_code == 200, r.text




# ---------------------------------------------------------------- batch 5: push, rooms, rest, cache order


def test_socket_pushes_state_to_the_other_player():
    from starlette.testclient import TestClient
    with TestClient(app) as tc:
        created = tc.post("/sessions").json()
        sid, host_id = created["session_id"], created["member_id"]
        assert tc.post(f"/sessions/{sid}/start?use_mock=true&starting_level=01_treasure_dungeon",
                       headers={"X-Member-Id": host_id}).status_code == 200
        with tc.websocket_connect(f"/sessions/{sid}/ws") as ws:
            ws.send_json({"token": main_module.GAME_CLIENT_TOKEN or "", "member_id": host_id})
            first = ws.receive_json()
            assert first["type"] == "state" and len(first["state"]["members"]) == 1
            guest = tc.post(f"/sessions/{sid}/join", json={"name": "Bo"}).json()
            pushed = ws.receive_json()
            assert pushed["type"] == "state" and [m["name"] for m in pushed["state"]["members"]] == ["Player 1", "Bo"]
            ws.send_json({"type": "resync"})
            assert ws.receive_json()["type"] == "state"
            assert guest["member_id"]
        with tc.websocket_connect(f"/sessions/{sid}/ws") as bad:
            bad.send_json({"token": "x", "member_id": "nobody"})
            import pytest as _p
            from starlette.websockets import WebSocketDisconnect as _D
            with _p.raises(_D):
                bad.receive_json()


def test_reaction_window_has_no_rest_any_more():
    from core.parser.response_parser import ResponseParser
    from core.prompts.prompt_builder import REACTION_WINDOW_SECTION
    p = ResponseParser()
    s = p.parse_response_sections("<response>\n### Player View\nQuiet.\n\n### Reaction Window\n\n</response>")
    assert "at_rest" not in s and "next_event_ms" not in s and s["reaction_window_ms"] is None
    s = p.parse_response_sections("<response>\n### Player View\nGo.\n\n### Reaction Window\n20\n</response>")
    assert s["reaction_window_ms"] == 20000
    assert "rest" not in REACTION_WINDOW_SECTION.lower().split()


@pytest.mark.asyncio
async def test_narration_is_pushed_to_the_other_players_in_the_room():
    async with _client() as client:
        sid, host = await _started(client, level="00_one_tool")
        guest, _ = await _joined(client, sid)
        entry = main_module._sessions[sid]
        host_m, guest_m = entry["members"][0], entry["members"][1]
        sent = []

        class Sock:
            def __init__(self, who): self.who = who
        socks = {host_m["member_id"]: Sock("host"), guest_m["member_id"]: Sock("guest")}
        main_module._ws_clients[sid] = {k: {v} for k, v in socks.items()}

        async def fake_send(ws, message):
            sent.append((ws.who, message))
            return True
        orig = main_module._ws_send
        main_module._ws_send = fake_send
        try:
            feed = main_module._open_feed(sid, "r1")
            publish = main_module._narration_publisher(sid, entry, feed, host_m["member_id"])
            publish("The door creaks")
            await asyncio.sleep(0.05)
        finally:
            main_module._ws_send = orig
            main_module._ws_clients.pop(sid, None)
        assert sent == [("guest", {"type": "narration", "text": "The door creaks"})]  # not the sender
        assert feed.text == "The door creaks"


@pytest.mark.asyncio
async def test_each_room_has_its_own_clock_and_an_empty_room_does_not_tick():
    async with _client() as client:
        sid, host = await _started(client, level="00_one_tool")
        await _joined(client, sid)
        entry = main_module._sessions[sid]
        key, room = main_module._clock_key(sid)
        assert room == "00_one_tool" and key in main_module._mp_timers
        # Everybody left this room: its timer fires but plays nothing (the room is frozen).
        for m in entry["members"]:
            m["room"] = "one_tool_medusa"
        assert main_module._room_members(entry, "00_one_tool") == []
        v = _version(sid)
        await main_module._mp_timer(sid, 0, "00_one_tool")
        assert _version(sid) == v


def test_a_room_left_empty_gets_a_catch_up_note_on_return():
    from core.engine.session import room_gap_note
    assert room_gap_note(600) == ("No player was in this room for about 10 minutes. Before anything else, apply what "
                                  "that much time would change here, and mention it briefly in the Player View.")


@pytest.mark.asyncio
async def test_prompt_puts_stable_parts_first_and_volatile_last():
    async with _client() as client:
        sid, host = await _started(client)
        await _joined(client, sid)
        session = main_module._sessions[sid]["orchestrator"].session
        session.designer_note = "Designer note: keep it spooky."
        p = session.build_turn_prompt("look")
        data = p.index("\nData:\n")
        assert p.index("Multiplayer") < data and p.index("Designer note") < data
        assert data < p.index("- Notes:") < p.index("Bo joins.") < p.index("- Command: look") < p.index("- RandomData:")



# ---------------------------------------------------------------- batch 7: playtest fixes
@pytest.mark.asyncio
async def test_a_returning_player_reclaims_their_seat():
    async with _client() as client:
        sid, host = await _started(client)
        guest, out = await _joined(client, sid)
        entry = main_module._sessions[sid]
        # Same browser, same game: the earlier member id gets the seat back, no new join note.
        notes = list(entry["orchestrator"].session.prompt_notes)
        r = await client.post(f"/sessions/{sid}/join", json={"name": "Bo", "member_id": out["member_id"]})
        assert r.status_code == 200 and r.json()["member_id"] == out["member_id"] and r.json()["rejoined"]
        assert len(entry["members"]) == 2 and entry["orchestrator"].session.prompt_notes == notes
        # Another device, same name, while Bo's client is still around: no takeover.
        assert (await client.post(f"/sessions/{sid}/join", json={"name": "Bo"})).status_code == 409
        # Bo's client is gone: the seat under his name is his again.
        main_module._client_seen[sid][out["member_id"]] -= 60
        r = await client.post(f"/sessions/{sid}/join", json={"name": "Bo"})
        assert r.status_code == 200 and r.json()["member_id"] == out["member_id"]


@pytest.mark.asyncio
async def test_a_closed_socket_leaves_after_the_grace_and_notes_the_next_tick(monkeypatch):
    monkeypatch.setattr(main_module, "WS_LEAVE_GRACE_SEC", 0.0)
    async with _client() as client:
        sid, host = await _started(client)
        guest, out = await _joined(client, sid)
        entry = main_module._sessions[sid]
        main_module._client_seen[sid][out["member_id"]] -= 5  # its last heartbeat was before the close
        main_module._schedule_ws_leave(sid, out["member_id"])
        await asyncio.sleep(0.05)
        assert [m["name"] for m in entry["members"]] == ["Player 1"]
        assert "Bo has left. Mention it and remove Bo." in entry["orchestrator"].session.build_turn_prompt("look")
        # The last player's socket closing drops nobody: the session just freezes.
        main_module._schedule_ws_leave(sid, entry["members"][0]["member_id"])
        await asyncio.sleep(0.05)
        assert len(entry["members"]) == 1


@pytest.mark.asyncio
async def test_coming_back_after_everybody_was_gone_gets_the_catch_up_note():
    async with _client() as client:
        sid, host = await _started(client, level="00_one_tool")
        entry = main_module._sessions[sid]
        session = entry["orchestrator"].session
        session.prompt_notes = []
        await client.get(f"/sessions/{sid}/state", headers=host)
        assert session.prompt_notes == []  # the player never left
        for k in main_module._client_seen[sid]:
            main_module._client_seen[sid][k] -= 200
        entry["last_tick_mono"] = time.monotonic() - 200  # not 0.0: that depends on machine uptime
        await client.get(f"/sessions/{sid}/state", headers=host)
        assert len(session.prompt_notes) == 1 and session.prompt_notes[0].startswith(
            "No player was in this room for about 3 minutes.")
        await client.get(f"/sessions/{sid}/state", headers=host)
        assert len(session.prompt_notes) == 1


@pytest.mark.asyncio
async def test_rename_stays_pending_until_the_model_creates_the_new_body():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        _give_body(sid, "Bo")
        _give_body(sid, "Bo_Inventory")
        entry = main_module._sessions[sid]
        await client.post(f"/sessions/{sid}/name", json={"name": "Cy"}, headers=guest)
        guest_member = next(m for m in entry["members"] if not m["host"])
        await _cmd(client, sid, host, "look")
        await _cmd(client, sid, guest, "look")  # mock tick does not rename the body
        assert guest_member.get("rename") == {"body": "Cy", "inventory": "Cy_Inventory"}
        assert guest_member["body"] == "Bo"
        _give_body(sid, "Cy")
        _give_body(sid, "Cy_Inventory")
        main_module._mp_adopt_renames(entry)
        assert guest_member["body"] == "Cy" and guest_member["inventory"] == "Cy_Inventory"
        assert "rename" not in guest_member


@pytest.mark.asyncio
async def test_back_to_back_renames_do_not_promise_the_same_body():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        session = main_module._sessions[sid]["orchestrator"].session
        session.current_objects["Bo"] = {"state": "a; ControlledBy: Bo", "in_grid": True}
        session.current_objects["Bo_Inventory"] = {"state": "[]", "in_grid": False}
        await client.post(f"/sessions/{sid}/name", json={"name": "Player 001"}, headers=host)
        renamed = await client.post(f"/sessions/{sid}/name", json={"name": "Player_001"}, headers=guest)
        assert renamed.status_code == 200, renamed.text
        members = main_module._sessions[sid]["members"]
        bodies = [m["rename"]["body"] for m in members]
        assert bodies[0] != bodies[1]
        assert "Player_001" in bodies


@pytest.mark.asyncio
async def test_host_rename_reserves_the_body_before_the_model_creates_it():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid, name="Bo")
        session = main_module._sessions[sid]["orchestrator"].session
        session.current_objects["Bo"] = {"state": "a; ControlledBy: Bo", "in_grid": True}
        await client.post(f"/sessions/{sid}/name", json={"name": "Ann-1"}, headers=host)
        host_member = main_module._sessions[sid]["members"][0]
        assert host_member["rename"]["body"] == "Ann1"
        reserved = main_module._mp_reserved_names(main_module._sessions[sid], sid)
        assert "Ann1" in reserved
        assert mp.body_name_for("Ann1", reserved) != "Ann1"


@pytest.mark.asyncio
async def test_long_multiplayer_command_is_kept_whole():
    async with _client() as client:
        sid, host = await _started(client)
        guest, _ = await _joined(client, sid)
        _give_body(sid, "Bo")
        main_module._mp_arm(sid, 20.0)
        chant = "a" * 3996 + " end"
        assert len(chant) == 4000
        first = await _cmd(client, sid, host, chant)
        assert first["queued"] is True
        assert main_module._sessions[sid]["mp_pending"][host["X-Member-Id"]] == chant
        await _cmd(client, sid, guest, "wait")
        assert chant in main_module._sessions[sid]["mp_last_action"]
        main_module._mp_disarm(sid)
