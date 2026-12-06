"""The level assistant editing and creating several levels of one dungeon (mocked model)."""

from __future__ import annotations

import copy

import pytest
from httpx import ASGITransport, AsyncClient

import core.main as main_module
from core.assistant.quota import DailyQuota
from core.assistant.service import parse_model_answer, run_assistant
from core.levels.dungeon import DUNGEON_MAX_LEVELS

from test_level_assistant import FakeClient


def room(name: str, *exits: str, entry: bool = False) -> dict:
    return {
        "level_name": name,
        "Behaviors": {"Exit": " ".join(f"EastExit leads to '{e}'." for e in exits) or "No exits."},
        "Objects": {
            "PlayerBody": {"z_index": 500, "in_grid": True, "state": "ok", "sprite_description": "knight"},
            "Floor": {"z_index": 10, "in_grid": True, "state": "stone", "sprite_description": "floor"},
            "EastExit": {"z_index": 20, "in_grid": True, "state": "open", "sprite_description": "arch"},
        },
        "Grid": [["Floor;PlayerBody", "Floor", "EastExit"]],
        "InitialMessage": f"{name}.",
        "PlayerInstructions": "",
        "Entrypoint": entry,
    }


def strip(level: dict) -> dict:
    return {k: v for k, v in level.items() if k != "level_name"}


TEMPLATE = strip(room("99_level_template", entry=True))
PUBLISHED = {"99_level_template": TEMPLATE, "pub_start": strip(room("pub_start", "cellar", entry=True))}


def link(target: str) -> dict:
    return {"op": "set_behavior", "key": "Exit", "value": f"EastExit leads to '{target}'."}


@pytest.fixture
def quota(tmp_path) -> DailyQuota:
    return DailyQuota(limit_usd=2.5, path=tmp_path / "quota.json")


async def ask(client, quota, *, level=None, library=None, published=None):
    return await run_assistant(
        message="Do it",
        level=level or room("cellar", "attic"),
        history=[],
        published=PUBLISHED if published is None else published,
        library={"attic": strip(room("attic")), "elsewhere": strip(room("elsewhere"))} if library is None else library,
        quota=quota,
        client_for_model=lambda model: client,
    )


async def test_edits_another_level_and_creates_a_linked_one(quota):
    client = FakeClient({"reply": "This patch adds a vault behind the attic.", "patch": None, "levels": [
        {"level": "attic", "ops": [link("vault")]},
        {"level": "vault", "new": True, "ops": [{"op": "set_field", "field": "InitialMessage", "value": "A vault."}]},
    ]})
    out = await ask(client, quota)
    assert out.patch_error == "" and out.patch is None
    by_name = {c.level_name: c for c in out.changes}
    assert set(by_name) == {"attic", "vault"}
    assert by_name["attic"].before["Behaviors"]["Exit"] == "No exits."
    assert "'vault'" in by_name["attic"].level["Behaviors"]["Exit"]
    vault = by_name["vault"]
    assert vault.new and vault.before is None and vault.level["level_name"] == "vault"
    assert vault.level["Entrypoint"] is False  # copied from the template, never an entry
    assert vault.level["InitialMessage"] == "A vault."
    assert set(out.dungeon) == {"pub_start", "cellar", "attic", "vault"}
    # The prompt tells the model the dungeon's size and cap.
    assert f"Dungeon: 3 of at most {DUNGEON_MAX_LEVELS} levels; entry level: pub_start." in client.calls[0]["messages"][-1]["content"]


async def test_failing_batch_returns_nothing(quota):
    # The new level is created but never linked, twice: nothing comes back, not even the valid part.
    bad = {"reply": "Try this.", "patch": {"ops": [{"op": "set_field", "field": "InitialMessage", "value": "Hi"}]},
           "levels": [{"level": "orphan", "new": True, "ops": []}]}
    client = FakeClient(bad, bad)
    out = await ask(client, quota)
    assert out.changes == [] and out.patch is None and out.level is None
    assert "not linked to this dungeon" in out.patch_error
    assert "not linked" in client.calls[1]["messages"][-1]["content"]


async def test_new_name_collision_ignores_case(quota):
    client = FakeClient(
        {"reply": "New attic.", "levels": [{"level": "Attic", "new": True, "ops": []}]},
        {"reply": "Ok.", "patch": None},
    )
    out = await ask(client, quota)
    assert out.changes == []
    assert "A level named 'attic' already exists" in client.calls[1]["messages"][-1]["content"]


async def test_levels_outside_the_dungeon_cannot_be_edited(quota):
    client = FakeClient(
        {"reply": "Edit.", "levels": [{"level": "elsewhere", "ops": [link("x")]}]},
        {"reply": "Ok.", "patch": None},
    )
    await ask(client, quota)
    assert "'elsewhere' is not in this dungeon" in client.calls[1]["messages"][-1]["content"]


async def test_assistant_never_sets_entrypoint(quota):
    flag = {"op": "set_field", "field": "Entrypoint", "value": True}
    client = FakeClient({"reply": "Entry.", "patch": {"ops": [flag]}}, {"reply": "Entry.", "patch": {"ops": [flag]}})
    out = await ask(client, quota)
    assert out.changes == [] and "never set Entrypoint" in out.patch_error


def _rooms_up_to(last: int) -> dict:
    # cellar (edited, passed separately) -> r1 -> ... -> r{last}.
    lib = {f"r{i}": strip(room(f"r{i}", f"r{i + 1}")) for i in range(1, last)}
    lib[f"r{last}"] = strip(room(f"r{last}"))
    return lib


async def test_level_at_the_cap_ok_one_over_rejected(quota):
    n = DUNGEON_MAX_LEVELS
    last_before, at_cap, over = n - 2, n - 1, n
    level = room("cellar", "r1", entry=True)
    create = {"reply": "One more.", "levels": [
        {"level": f"r{last_before}", "ops": [link(f"r{at_cap}")]}, {"level": f"r{at_cap}", "new": True, "ops": []},
    ]}
    out = await ask(FakeClient(create), quota, level=level, library=_rooms_up_to(last_before), published={"99_level_template": TEMPLATE})
    assert out.patch_error == "" and len(out.dungeon) == n

    library = _rooms_up_to(last_before)
    library[f"r{last_before}"] = strip(room(f"r{last_before}", f"r{at_cap}"))
    library[f"r{at_cap}"] = strip(room(f"r{at_cap}"))
    one_over = {"reply": "One more.", "levels": [
        {"level": f"r{at_cap}", "ops": [link(f"r{over}")]}, {"level": f"r{over}", "new": True, "ops": []},
    ]}
    client = FakeClient(one_over, one_over)
    out = await ask(client, quota, level=level, library=library, published={"99_level_template": TEMPLATE})
    assert out.changes == []
    assert f"at most {n} scenes" in out.patch_error and f"{n + 1} scenes" in out.patch_error


async def test_read_round_sends_full_levels(quota):
    client = FakeClient({"reply": "", "read": ["attic", "elsewhere"]}, {"reply": "Seen it.", "patch": None})
    out = await ask(client, quota)
    assert out.reply == "Seen it." and len(client.calls) == 2
    sent = client.calls[1]["messages"][-1]["content"]
    assert '<level name="attic">' in sent and "elsewhere" not in sent  # only dungeon levels


def test_parse_reads_levels_and_patch():
    answer = parse_model_answer('{"reply": "x", "patch": {"ops": [{"op": "remove_behavior", "key": "A"}]},'
                                ' "levels": [{"level": "b", "new": true, "copy_of": "a", "ops": []}]}')
    assert answer.batch[0]["level"] == "" and answer.batch[1] == {"level": "b", "ops": [], "new": True, "copy_of": "a"}


@pytest.fixture
def api(monkeypatch, tmp_path):
    holder = {"client": FakeClient(), "quota": DailyQuota(limit_usd=2.5, path=tmp_path / "api_quota.json")}
    monkeypatch.setattr(main_module, "_assistant_client", lambda model: holder["client"])
    monkeypatch.setattr(main_module, "_assistant_quota", lambda: holder["quota"])
    monkeypatch.setattr(main_module, "GAME_CLIENT_TOKEN", None)
    return holder


async def test_endpoint_uses_sent_library_and_returns_changes(api):
    api["client"] = FakeClient({"reply": "Link it.", "levels": [{"level": "my_attic", "ops": [link("my_cellar")]}]})
    level = room("my_cellar", "my_attic")
    async with AsyncClient(transport=ASGITransport(app=main_module.app), base_url="http://test") as c:
        sid = (await c.post("/sessions")).json()["session_id"]
        r = await c.post(f"/sessions/{sid}/assistant", json={
            "message": "Link back", "level": copy.deepcopy(level), "levels": {"my_attic": room("my_attic")},
        })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["dungeon_max_levels"] == DUNGEON_MAX_LEVELS
    assert [c["level_name"] for c in data["changes"]] == ["my_attic"]
    assert data["changes"][0]["before"]["Behaviors"]["Exit"] == "No exits."
    assert data["patch"] is None and sorted(data["dungeon"]) == ["my_attic", "my_cellar"]
