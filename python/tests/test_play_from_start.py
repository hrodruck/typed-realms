"""Tests for "Play from start": dungeon start resolution, the endpoint, and the headless path."""

import copy
import json

import pytest
from httpx import ASGITransport, AsyncClient

from core.engine import GameSession
from core.headless.play_from_start import load_library_file, plan_play_from_start
from core.levels import LevelRepository
from core.levels.dungeon import dungeon_entrypoints, level_links, resolve_play_from_start
from core.main import app


def _lvl(behaviors, entry=False):
    return {"Entrypoint": entry, "Behaviors": behaviors}


LEVELS = {
    "start_a": _lvl({"Exit": "NorthExit leads to 'hall_a'."}, entry=True),
    "hall_a": _lvl({"Exit": "Set NewLevel to vault_a. Back door returns to start_a."}),
    "vault_a": _lvl({"Exit": "Dead end."}),
    "start_b": _lvl({"Exit": "Leads to hall_a too."}, entry=True),
    "orphan": _lvl({"Exit": "Leads to orphan_2."}),
    "orphan_2": _lvl({}),
    "solo": _lvl({}, entry=True),
}


def test_links_need_whole_word_names():
    links = level_links({"a": _lvl({"x": "go to hall_a_extra or ahall_a"}), "hall_a": _lvl({})})
    assert links["a"] == set()
    links = level_links({"a": _lvl({"x": "go to 'hall_a'."}), "hall_a": _lvl({})})
    assert links["a"] == {"hall_a"}


def test_single_dungeon_found_through_several_rooms():
    levels = {k: v for k, v in LEVELS.items() if k != "start_b"}
    r = resolve_play_from_start("vault_a", levels)
    assert (r.entrypoint, r.reason, r.candidates) == ("start_a", "single_dungeon", ["start_a"])


def test_entrypoint_level_starts_its_own_dungeon():
    r = resolve_play_from_start("start_a", LEVELS, last_entrypoint="solo")
    assert (r.entrypoint, r.reason) == ("start_a", "edited_level_is_entrypoint")


def test_several_dungeons_prefer_last_entrypoint_when_it_matches():
    assert dungeon_entrypoints("vault_a", LEVELS) == ["start_a", "start_b"]
    assert resolve_play_from_start("vault_a", LEVELS, "start_b").entrypoint == "start_b"
    r = resolve_play_from_start("vault_a", LEVELS, "solo")
    assert (r.entrypoint, r.reason) == ("start_a", "first_candidate")


def test_no_dungeon_uses_last_entrypoint_or_nothing():
    r = resolve_play_from_start("orphan_2", LEVELS, "solo")
    assert (r.entrypoint, r.reason, r.candidates) == ("solo", "last_entrypoint", [])
    r = resolve_play_from_start("orphan_2", LEVELS, "gone")
    assert (r.entrypoint, r.reason) == (None, "none")
    assert r.entrypoints == ["solo", "start_a", "start_b"]


def test_published_one_tool_rooms_start_at_00_one_tool():
    repo = LevelRepository("levels")
    levels = {n: repo.get_level(n) for n in repo.list_levels()}
    for room in ("one_tool_east", "one_tool_medusa", "one_tool_west", "one_tool_exit"):
        assert resolve_play_from_start(room, levels).entrypoint == "00_one_tool"
    # 01_treasure_dungeon is no longer an entry (Nov 27, 2026): its dungeon starts in the Hall of Inspiration.
    assert resolve_play_from_start("treasure_dungeon_level_3", levels).entrypoint == "07_hall_of_inspiration"


@pytest.mark.asyncio
async def test_endpoint_overlays_library_levels():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.post("/levels/play-from-start", json={"level": "one_tool_east"})
        assert r.status_code == 200
        assert r.json()["entrypoint"] == "00_one_tool"
        assert r.json()["reason"] == "single_dungeon"

        library = {
            "my_start": _lvl({"Door": "The door leads to my_room."}, entry=True),
            "my_room": _lvl({"Door": "Back to my_start."}),
        }
        r = await client.post(
            "/levels/play-from-start",
            json={"level": "my_room", "levels": library, "last_entrypoint": "03_chess"},
        )
        body = r.json()
        assert body["entrypoint"] == "my_start"
        assert body["candidates"] == ["my_start"]
        assert "my_start" in body["entrypoints"] and "00_one_tool" in body["entrypoints"]

        r = await client.post(
            "/levels/play-from-start",
            json={"level": "no_such_level", "last_entrypoint": "03_chess"},
        )
        assert r.json()["entrypoint"] == "03_chess"
        assert r.json()["reason"] == "last_entrypoint"


def _full_level(repo, name):
    data = copy.deepcopy(repo.get_level(name))
    data["level_name"] = name
    return data


def test_headless_plan_syncs_library_and_starts_at_dungeon(tmp_path):
    repo = LevelRepository("levels")
    session = GameSession(repo)
    east = _full_level(repo, "one_tool_east")
    east["InitialMessage"] = "Edited east room"
    lib_file = tmp_path / "level_library.json"
    lib_file.write_text(json.dumps({"one_tool_east": east}), encoding="utf-8")

    library = load_library_file(lib_file)
    plan = plan_play_from_start(session, repo, "one_tool_east", library)
    assert plan.entrypoint == "00_one_tool"
    assert plan.registered == ["one_tool_east"] and plan.failed == []
    assert session.get_registered_levels()["one_tool_east"]["InitialMessage"] == "Edited east room"

    session.start_run(starting_level=plan.entrypoint)
    assert session.current_level_name == "00_one_tool"


def test_headless_plan_override_and_failure(tmp_path):
    repo = LevelRepository("levels")
    plan = plan_play_from_start(GameSession(repo), repo, "one_tool_east", entrypoint_override="03_chess")
    assert plan.entrypoint == "03_chess"
    with pytest.raises(ValueError):
        plan_play_from_start(GameSession(repo), repo, "no_such_level", last_entrypoint="nope")
    single = tmp_path / "one.json"
    single.write_text(json.dumps(_full_level(repo, "03_chess")), encoding="utf-8")
    assert list(load_library_file(single)) == ["03_chess"]