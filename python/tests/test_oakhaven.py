"""Oakhaven Square: four connected outdoor town districts, one entry scene."""

from __future__ import annotations

import json
from pathlib import Path

from core.api.behaviors_validation import validate_behaviors_dict
from core.api.level_validation import validate_level_structure
from core.api.models import LevelApplyRequest
from core.engine.tick_chain import live_clock, realm_max_ticks
from core.levels import LevelRepository
from core.levels.dungeon import level_links, reachable_from
from core.levels.patch import validate_level_dict
from core.llm.scene_config import parse_scene_llm

SQUARE = "10_oakhaven_square"
MARKET = "oakhaven_market"
TAVERN = "oakhaven_tavern"
GATE = "oakhaven_gate"
REALM = {
    SQUARE: {MARKET, TAVERN, GATE},
    MARKET: {SQUARE},
    TAVERN: {SQUARE},
    GATE: {SQUARE},
}
TEMPLATE = Path(__file__).resolve().parents[1] / "levels" / "99_level_template.json"
TOWN_ROADS = (
    "Walking onto a road exit tile transitions to the connected town district named in "
    "that exit's state. Include every player's body and inventory in PersistencyKeys, and "
    "note in MessageToNewLevel which road they arrived from so they spawn beside that entrance."
)
TOWN_PEACE = (
    "Townsfolk and guards keep the peace in town. Hostile acts against residents make "
    "nearby guards intervene and bystanders flee or call for help."
)
TRADING = (
    "Merchants and craftspeople trade goods or services for gold according to their state "
    "and stock. Haggling uses a check (target 12) for a modest discount on success or a "
    "firmer refusal on failure."
)
LLM = {"provider": "cerebras", "model": "inkling-2-small", "reasoning_effort": "low"}
NO_WAITING = (
    "This realm does not wait for the player. A command that says the player made no new "
    "command this tick means they hesitated: they stand still, and the world goes on."
)
ONE_ACTION = (
    "Each tick the player gets one action: a Move of up to 3 Manhattan tiles, or one Interact "
    "such as talking, trading, a look or using an object. A queued Move names its destination "
    "tile, and each tick covers up to 3 tiles toward it."
)


def _levels(repo: LevelRepository) -> dict:
    return {name: repo.get_level(name) for name in REALM}


def test_every_scene_validates_and_keeps_town_rules(level_repo: LevelRepository):
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))["Behaviors"]
    styles = set()
    for name, data in _levels(level_repo).items():
        validate_behaviors_dict(data["Behaviors"])
        validate_level_structure(LevelApplyRequest(level_name=name, **data), require_name=True)
        validate_level_dict({"level_name": name, **data}, require_name=True)
        assert data["LiveClock"] is True and live_clock(data), name
        assert data["MaxTicks"] == 30 and realm_max_ticks(data) == 30, name
        assert "TwoActions" not in data["Behaviors"], name
        assert data["Behaviors"]["OneAction"] == ONE_ACTION, name
        assert data["Behaviors"]["NoWaiting"] == NO_WAITING, name
        assert data["Behaviors"]["TownRoads"] == TOWN_ROADS
        assert data["Behaviors"]["TownPeace"] == TOWN_PEACE
        assert data["Behaviors"]["Trading"] == TRADING
        assert data["Behaviors"]["General"] == template["General"]
        assert data["LLM"] == LLM
        parsed = parse_scene_llm(data)
        assert parsed is not None
        assert (parsed.provider, parsed.model, parsed.reasoning_effort) == (
            "cerebras",
            "inkling-2-small",
            "low",
        )
        assert len(data["Grid"]) == 10 and all(len(row) == 10 for row in data["Grid"])
        placed = {t.strip() for row in data["Grid"] for cell in row for t in cell.split(";") if t.strip()}
        assert placed <= set(data["Objects"]), (name, placed - set(data["Objects"]))
        assert sum(cell.split(";").count("PlayerBody") for row in data["Grid"] for cell in row) == 1, name
        styles.add(data["SpriteStyle"])
        for obj in data["Objects"].values():
            desc = str(obj.get("sprite_description", "")).lower()
            for banned in ("blood", "gore", "wound", "corpse"):
                assert banned not in desc, (name, desc)
    assert len(styles) == 1
    style = next(iter(styles)).lower()
    for banned in ("well", "forge", "tavern", "gate", "stall", "npc", "guard"):
        assert banned not in style


def test_realm_links_one_entry_and_start_kit(level_repo: LevelRepository):
    levels = _levels(level_repo)
    links = level_links(levels)
    assert links == REALM
    assert reachable_from(SQUARE, links) == set(REALM)
    assert [n for n, d in levels.items() if d["Entrypoint"]] == [SQUARE]
    square = levels[SQUARE]
    assert square["Objects"]["Inventory"]["state"] == '["worn dagger", "15 gold"]'
    start = [
        (y, x)
        for y, row in enumerate(square["Grid"])
        for x, cell in enumerate(row)
        if "PlayerBody" in cell.split(";")
    ]
    assert start == [(8, 4)]
    catalog = {e["name"]: e for e in level_repo.list_catalog()}
    assert catalog[SQUARE]["entrypoint"] is True
    for name in (MARKET, TAVERN, GATE):
        assert catalog[name]["entrypoint"] is False
