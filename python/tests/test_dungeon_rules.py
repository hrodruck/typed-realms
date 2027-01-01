"""Dungeon rules: at most DUNGEON_MAX_LEVELS levels and one entry level per dungeon (Nov 27, 2026)."""

from __future__ import annotations

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.levels import LevelRepository
from core.levels.dungeon import (
    DUNGEON_MAX_LEVELS,
    check_dungeon_change,
    dungeon_of,
    dungeons,
    entrypoint_warning,
    entrypoints_in,
    merge_levels,
)

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"


def lvl(*exits: str, entry: bool = False) -> dict:
    return {"Behaviors": {"Exit": " ".join(f"Exit leads to '{e}'." for e in exits)}, "Entrypoint": entry}


def chain(prefix: str, count: int, entry: bool = True) -> dict:
    """prefix_0 -> prefix_1 -> ... (prefix_0 is the entry)."""
    return {
        f"{prefix}_{i}": lvl(*([f"{prefix}_{i + 1}"] if i + 1 < count else []), entry=entry and i == 0)
        for i in range(count)
    }


def test_cap_constant_is_ten():
    assert DUNGEON_MAX_LEVELS == 30


def test_zero_entry_levels_allowed_but_warned():
    levels = chain("a", 3, entry=False)
    after = dict(levels, a_2=lvl("a_1"))
    assert check_dungeon_change(["a_2"], levels, after) == []
    assert "no entry scene" in entrypoint_warning("a_1", levels)


def test_link_merging_two_entries_is_rejected():
    before = {**chain("a", 2), **chain("b", 2)}
    after = dict(before, a_1=lvl("b_0"))
    problems = check_dungeon_change(["a_1"], before, after)
    assert len(problems) == 1 and "only one entry scene" in problems[0] and "a_0, b_0" in problems[0]


def test_marking_a_second_entry_is_rejected():
    before = chain("a", 3)
    after = dict(before, a_2=lvl(entry=True))
    assert "only one entry scene" in " ".join(check_dungeon_change(["a_2"], before, after))


def test_cap_exactly_at_limit_ok_one_over_rejected():
    n = DUNGEON_MAX_LEVELS
    before = chain("a", n - 1)
    at_cap = dict(before, **{f"a_{n-2}": lvl(f"a_{n-1}"), f"a_{n-1}": lvl()})
    assert len(dungeon_of("a_0", at_cap)) == n
    assert check_dungeon_change([f"a_{n-2}", f"a_{n-1}"], before, at_cap) == []
    over = dict(at_cap, **{f"a_{n-1}": lvl(f"a_{n}"), f"a_{n}": lvl()})
    problems = check_dungeon_change([f"a_{n-1}", f"a_{n}"], at_cap, over)
    assert problems and f"at most {n} scenes" in problems[0] and f"{n + 1} scenes" in problems[0]


def test_link_merging_past_the_cap_is_rejected():
    before = {**chain("a", 16), **chain("b", 15, entry=False)}
    after = dict(before, a_15=lvl("b_0"))
    assert f"at most {DUNGEON_MAX_LEVELS}" in " ".join(check_dungeon_change(["a_15"], before, after))


def test_unlinking_splits_and_each_part_keeps_its_own_rules():
    before = chain("a", 4)
    after = dict(before, a_1=lvl())  # a_1 no longer leads to a_2
    assert dungeon_of("a_0", after) == {"a_0", "a_1"}
    assert dungeon_of("a_2", after) == {"a_2", "a_3"}
    assert check_dungeon_change(["a_1"], before, after) == []
    assert entrypoint_warning("a_0", after) == ""
    assert "no entry scene" in entrypoint_warning("a_3", after)


def test_cycles_and_self_links():
    levels = {"x": lvl("x", "y", entry=True), "y": lvl("z"), "z": lvl("x")}
    assert dungeon_of("x", levels) == {"x", "y", "z"}
    assert check_dungeon_change(["x"], levels, levels) == []


def test_links_to_missing_levels_are_ignored():
    levels = {"x": lvl("ghost", "y", entry=True), "y": lvl()}
    assert dungeon_of("x", levels) == {"x", "y"}
    # Deleting a level leaves a dangling link that no longer counts.
    after = {"x": levels["x"]}
    assert dungeon_of("x", after) == {"x"}


def test_deleting_the_entry_level_leaves_a_warning():
    levels = chain("a", 3)
    after = {k: v for k, v in levels.items() if k != "a_0"}
    assert entrypoints_in(dungeon_of("a_1", after), after) == []
    assert "no entry scene" in entrypoint_warning("a_1", after)


def test_already_broken_dungeon_stays_editable_but_cannot_get_worse():
    before = {"a": lvl("b", entry=True), "b": lvl(entry=True), "c": lvl(entry=True)}
    edited = dict(before, b=lvl("a", entry=True))
    assert check_dungeon_change(["b"], before, edited) == []
    worse = dict(before, b=lvl("c", entry=True))
    assert "3: a, b, c" in " ".join(check_dungeon_change(["b"], before, worse))


def test_library_level_with_a_published_name_counts_once():
    published = chain("a", 10)
    library = {"a_5": lvl("a_6"), "a_9": lvl()}  # edited copies of published levels
    merged = merge_levels(published, library)
    assert len(dungeon_of("a_0", merged)) == 10
    assert check_dungeon_change(["a_5", "a_9"], published, merged) == []


@pytest.fixture(scope="module")
def published() -> dict:
    repo = LevelRepository(str(LEVELS_DIR))
    return {n: repo.get_level(n) or {} for n in repo.list_levels()}


def test_published_dungeons_follow_the_rules(published):
    for group in dungeons(published):
        assert len(group) <= DUNGEON_MAX_LEVELS, sorted(group)
        assert len(entrypoints_in(group, published)) <= 1, sorted(group)
    # Every published dungeon has exactly one entry level.
    no_entry = [sorted(g) for g in dungeons(published) if not entrypoints_in(g, published)]
    assert no_entry == []


# ---------------- endpoints ----------------


def _room(name: str, exit_to: str, entry: bool) -> dict:
    return {
        "level_name": name,
        "Behaviors": {"Exit": f"EastExit leads to '{exit_to}'."},
        "Objects": {
            "PlayerBody": {"z_index": 500, "in_grid": True, "state": "ok", "sprite_description": "knight"},
            "Floor": {"z_index": 10, "in_grid": True, "state": "stone", "sprite_description": "floor"},
        },
        "Grid": [["Floor;PlayerBody", "Floor"]],
        "InitialMessage": "Room.",
        "PlayerInstructions": "",
        "Entrypoint": entry,
    }


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", None)

    async def approve(behaviors, on_usage=None):
        from core.api.behaviors_moderation import ModerationResult

        return ModerationResult(approved=True, reason="")

    monkeypatch.setattr(main_module, "moderate_behaviors", approve)


async def test_apply_blocks_a_second_entry_in_the_dungeon(api):
    async with AsyncClient(transport=ASGITransport(app=main_module.app), base_url="http://test") as c:
        sid = (await c.post("/sessions")).json()["session_id"]
        # Links into the published one-tool dungeon, whose entry is 00_one_tool.
        r = await c.post(f"/sessions/{sid}/levels/register", json=_room("my_side_room", "prompt_warrior_east", True))
        assert r.status_code == 400 and "only one entry scene" in r.json()["detail"]
        r = await c.post(f"/sessions/{sid}/levels/register", json=_room("my_side_room", "prompt_warrior_east", False))
        assert r.status_code == 200, r.text


async def test_play_from_start_warns_without_an_entry(api):
    async with AsyncClient(transport=ASGITransport(app=main_module.app), base_url="http://test") as c:
        r = await c.post("/levels/play-from-start", json={
            "level": "lonely_b",
            "levels": {"lonely_a": lvl("lonely_b"), "lonely_b": lvl()},
        })
    assert r.status_code == 200
    assert "no entry scene" in r.json()["warning"]
