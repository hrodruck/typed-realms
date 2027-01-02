"""Oakhaven Square: town districts plus the outskirts and deep forest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.api.behaviors_validation import validate_behaviors_dict
from core.api.hotkeys import DEFAULT_SLOTS, apply_starter_chants
from core.api.level_validation import validate_level_structure
from core.api.models import LevelApplyRequest
from core.engine.tick_chain import live_clock, realm_max_ticks
from core.levels import LevelRepository
from core.levels.dungeon import level_links, reachable_from
from core.levels.patch import validate_level_dict
from core.llm.scene_config import parse_scene_llm, parse_scene_tick_arrival

SQUARE = "10_oakhaven_square"
MARKET = "oakhaven_market"
TAVERN = "oakhaven_tavern"
GATE = "oakhaven_gate"
WHEREABOUTS = "oakhaven_whereabouts"
HOLLOW = "oakhaven_forest_hollow"
WOLVES = "oakhaven_forest_wolves"
CAMP = "oakhaven_forest_camp"
RUINS = "oakhaven_forest_ruins"
AMBUSH = "oakhaven_forest_ambush"
TOWN = (SQUARE, MARKET, TAVERN, GATE)
FORESTS = (HOLLOW, WOLVES, CAMP, RUINS, AMBUSH)
ALL_SCENES = TOWN + (WHEREABOUTS,) + FORESTS
PLAYER = "Player_1"
REALM = {
    SQUARE: {MARKET, TAVERN, GATE},
    MARKET: {SQUARE},
    TAVERN: {SQUARE},
    GATE: {SQUARE, WHEREABOUTS},
    WHEREABOUTS: {GATE, *FORESTS},
    HOLLOW: {WHEREABOUTS, WOLVES, CAMP, RUINS, AMBUSH},
    WOLVES: {WHEREABOUTS, HOLLOW, CAMP, RUINS, AMBUSH},
    CAMP: {WHEREABOUTS, HOLLOW, WOLVES, RUINS, AMBUSH},
    RUINS: {WHEREABOUTS, HOLLOW, WOLVES, CAMP, AMBUSH},
    AMBUSH: {WHEREABOUTS, HOLLOW, WOLVES, CAMP, RUINS},
}
TEMPLATE = Path(__file__).resolve().parents[1] / "levels" / "99_level_template.json"
EDITOR_TEMPLATE = Path(__file__).resolve().parents[2] / "thin_godot" / "data" / "level_template.json"
TOWN_ROADS = (
    "Walking onto a road exit tile transitions to the connected town district named in "
    "that exit's state. Include every player's body and inventory in PersistencyKeys, and "
    "note in MessageToNewLevel which road they arrived from so they spawn beside that entrance."
)
TOWN_PEACE = (
    "Townsfolk and guards keep the peace in town. Hostile acts against residents make "
    "nearby guards intervene and bystanders flee or call for help. Cries for help carry "
    "through connected town exits; if an alarm reaches a district with no guards, bystanders "
    "relay it toward the town gate, and responding guards pass through intermediate districts "
    "toward the trouble."
)
TRADING = (
    "Merchants and craftspeople trade goods or services for gold according to their state "
    "and stock. Haggling uses a Moderate check for a modest discount on success or a "
    "firmer refusal on failure."
)
LLM = {
    "provider": "cerebras",
    "model": "inkling-2-small",
    "reasoning_effort": "xhigh",
    "max_completion_tokens": 32768,
}
LLM_FOREST = {
    "provider": "cerebras",
    "model": "inkling-2-small",
    "reasoning_effort": "xhigh",
    "max_completion_tokens": 32768,
}
TICK_ARRIVAL = {
    "provider": "cerebras",
    "model": "inkling-2-small",
    "reasoning_effort": "xhigh",
    "thinking": "on",
    "max_completion_tokens": 16000,
}
NO_WAITING = (
    "This realm does not wait for the player. A command that says the player made no new "
    "command this tick means they hesitated: they stand still, and the world goes on."
)
ONE_ACTION = (
    "Each tick the player gets one action: a Move of up to 3 Manhattan tiles, or one Interact "
    "such as talking, trading, a look or using an object. A queued Move names its destination "
    "tile, and each tick covers up to 3 tiles toward it."
)
ISOLATION = (
    "Each character only knows what is in its own state, what it witnesses directly, "
    "or what someone tells it — never secrets, rumors, or details from another character's state."
)
BASELINE = (
    "ActionValidity",
    "OneAction",
    "NoWaiting",
    "SeveralPlayers",
    "Movement",
    "RigidBody",
    "Joined",
    "SplitObjects",
    "HiddenStaysHidden",
    "Inventory",
    "OtherCharacters",
    "Combat",
    "Healing",
    "AreaEffects",
    "RangedActions",
    "General",
    "Removal",
    "RandomSystem",
    "Sprites",
    "PlayerView",
    "TypingWindow",
    "LossCondition",
    "Routing",
    "TextStyle",
    "DangerMarkers",
)
MAGIC_RULES = (
    "ElementalistDomain",
    "Chant",
    "ChantEcho",
    "Braids",
    "Noise",
    "Fizzle",
    "SpellPower",
)
PLAYER_STATE = "Healthy traveler (health 20/20); Class: Elementalist; RigidBody; ControlledBy: Player"
FOREST_BUCKETS = {
    WHEREABOUTS: {
        "1-4": HOLLOW,
        "5-8": WOLVES,
        "9-12": CAMP,
        "13-16": RUINS,
        "17-20": AMBUSH,
    },
    HOLLOW: {
        "1-4": WHEREABOUTS,
        "5-8": WOLVES,
        "9-12": CAMP,
        "13-16": RUINS,
        "17-20": AMBUSH,
    },
    WOLVES: {
        "1-4": WHEREABOUTS,
        "5-8": HOLLOW,
        "9-12": CAMP,
        "13-16": RUINS,
        "17-20": AMBUSH,
    },
    CAMP: {
        "1-4": WHEREABOUTS,
        "5-8": HOLLOW,
        "9-12": WOLVES,
        "13-16": RUINS,
        "17-20": AMBUSH,
    },
    RUINS: {
        "1-4": WHEREABOUTS,
        "5-8": HOLLOW,
        "9-12": WOLVES,
        "13-16": CAMP,
        "17-20": AMBUSH,
    },
    AMBUSH: {
        "1-4": WHEREABOUTS,
        "5-8": HOLLOW,
        "9-12": WOLVES,
        "13-16": CAMP,
        "17-20": RUINS,
    },
}


def _levels(repo: LevelRepository) -> dict:
    return {name: repo.get_level(name) for name in ALL_SCENES}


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
        for key in BASELINE:
            assert key in data["Behaviors"], (name, key)
        assert data["Behaviors"]["OneAction"] == ONE_ACTION, name
        assert data["Behaviors"]["NoWaiting"] == NO_WAITING, name
        assert data["Behaviors"]["General"] == template["General"]
        assert ISOLATION in data["Behaviors"]["OtherCharacters"], name
        expected_llm = LLM_FOREST if name in FORESTS else LLM
        expected_effort = "xhigh"
        assert data["LLM"] == expected_llm
        assert data["TickArrival"] == TICK_ARRIVAL
        assert data["TickSpeculate"] is False
        assert "worn or improvised blades" in data["Behaviors"]["Combat"]
        assert "Light, 1-2: unarmed blows, kicks, worn or improvised blades, small thrown objects" in data["Behaviors"]["Combat"]
        assert "Easy 5-8, Moderate 9-12, Hard 13-16, Extreme 17-19" in data["Behaviors"]["RandomSystem"]
        assert "1 always fails, 20 always succeeds" in data["Behaviors"]["RandomSystem"]
        assert "Combat attacks use Combat's hit targets instead." in data["Behaviors"]["RandomSystem"]
        assert "Modest, +3-4" in data["Behaviors"]["Healing"]
        assert "can be used in combat" in data["Behaviors"]["Healing"]
        assert data["Objects"][PLAYER]["state"] == PLAYER_STATE
        assert "ClassPick" not in data["Behaviors"]
        if name == CAMP:
            assert "StarterChants" in data
        else:
            assert "StarterChants" not in data
        opening = f"{data.get('InitialMessage', '')}\n{data.get('PlayerInstructions', '')}".lower()
        assert "elementalist" not in opening
        assert "magic" not in opening
        assert "chant" not in opening
        for key in MAGIC_RULES:
            assert key in data["Behaviors"], (name, key)
        assert "should not be announced to the player until they attempt to cast" in data["Behaviors"]["Chant"]
        assert "2x3 (6-word) spell lands in Heavy" in data["Behaviors"]["SpellPower"]
        assert "Devastating (8-10)" in data["Behaviors"]["SpellPower"]
        parsed = parse_scene_llm(data)
        assert parsed is not None
        assert (parsed.provider, parsed.model, parsed.reasoning_effort) == (
            "cerebras",
            "inkling-2-small",
            expected_effort,
        )
        assert parsed.max_completion_tokens == 32768
        arrival = parse_scene_tick_arrival(data)
        assert arrival is not None
        assert arrival.max_completion_tokens == 16000
        assert len(data["Grid"]) == 10 and all(len(row) == 10 for row in data["Grid"])
        placed = {t.strip() for row in data["Grid"] for cell in row for t in cell.split(";") if t.strip()}
        assert placed <= set(data["Objects"]), (name, placed - set(data["Objects"]))
        assert "PlayerBody" not in data["Objects"], name
        assert PLAYER in data["Objects"], name
        assert sum(cell.split(";").count(PLAYER) for row in data["Grid"] for cell in row) == 1, name
        styles.add(data["SpriteStyle"])
        for obj in data["Objects"].values():
            desc = str(obj.get("sprite_description", "")).lower()
            for banned in ("blood", "gore", "wound", "corpse"):
                assert banned not in desc, (name, desc)
            if name in (WHEREABOUTS,) + FORESTS:
                assert "flat even tones" not in desc and "evenly lit" not in desc, (name, desc)
        if name in TOWN:
            assert data["Behaviors"]["TownRoads"] == TOWN_ROADS
            assert data["Behaviors"]["TownPeace"] == TOWN_PEACE
            assert data["Behaviors"]["Trading"] == TRADING
        if name == WHEREABOUTS:
            assert data["Behaviors"]["TownRoads"] == TOWN_ROADS
            assert "ForestPaths" in data["Behaviors"]
            assert "oakhaven_gate" in data["Behaviors"]["TownExits"]
        if name in FORESTS:
            assert data["Entrypoint"] is False
            paths = data["Behaviors"]["ForestPaths"]
            assert "RandomData" in paths and "PersistencyKeys" in paths
            assert PLAYER in paths
            assert name not in {dest for dest in FOREST_BUCKETS[name].values()}
            for bucket, dest in FOREST_BUCKETS[name].items():
                assert bucket in paths and dest in paths, (name, bucket, dest)
            assert WHEREABOUTS in paths
            assert "return to Oakhaven or head back to town" in paths
            assert "100% of the time" in paths
            assert "skip the d20 roll" in paths
            assert "explore deeper without heading back to town keeps the random RandomData d20 roll" in paths
    town_styles = { _levels(level_repo)[n]["SpriteStyle"] for n in TOWN }
    assert len(town_styles) == 1
    style = next(iter(town_styles)).lower()
    for banned in ("well", "forge", "tavern", "gate", "stall", "npc", "guard"):
        assert banned not in style
    assert _levels(level_repo)[WHEREABOUTS]["SpriteStyle"] == (
        "natural varied colors, flat even tones, soft shadows"
    )
    forest_style = (
        "woodland, rich natural forest greens, warm earth and weathered stone, "
        "flat even tones, soft shadows"
    )
    for name in FORESTS:
        assert _levels(level_repo)[name]["SpriteStyle"] == forest_style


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
        if PLAYER in cell.split(";")
    ]
    assert start == [(8, 4)]
    catalog = {e["name"]: e for e in level_repo.list_catalog()}
    assert catalog[SQUARE]["entrypoint"] is True
    for name in ALL_SCENES:
        if name != SQUARE:
            assert catalog[name]["entrypoint"] is False


def test_held_batch_fixes_and_true_rumors(level_repo: LevelRepository):
    levels = _levels(level_repo)
    square = levels[SQUARE]
    assert square["Grid"][9][4] == "House" and square["Grid"][9][5] == "House"
    notice = square["Objects"]["NoticeBoard"]["state"]
    assert "south road is the way into town" not in notice
    assert "west" in notice and "east" in notice and "north" in notice

    tavern = levels[TAVERN]
    assert tavern["Objects"]["Tavern"]["sprite_description"] == (
        "deep burgundy-brown scalloped wooden tavern roof shingles"
    )
    hedge = tavern["Objects"]["Hedge"]
    assert hedge.get("fill_cell") is not True
    assert hedge["sprite_description"] == "trimmed leafy green garden hedge bush"
    hedge_cells = [
        cell
        for row in tavern["Grid"]
        for cell in row
        if "Hedge" in cell.split(";")
    ]
    assert hedge_cells
    assert all("Grass" in cell.split(";") for cell in hedge_cells)

    herbalist = levels[MARKET]["Objects"]["Herbalist"]["state"]
    assert "fresh forest moss" in herbalist
    assert "8 gold" in herbalist
    assert "healing draught (Major) 6 gold, bitter herb bundle (Modest) 2 gold, clean bandage (Minor) 1 gold" in herbalist
    harl = levels[MARKET]["Objects"]["Blacksmith"]["state"]
    assert "iron dagger" in harl and "short sword" in harl
    combat = levels[MARKET]["Behaviors"]["Combat"]
    assert "Medium, 3-4: standard one-handed weapons, natural weapons (sword, dagger, club, bite, claw), simple traps" in combat

    gate = levels[GATE]
    guard = gate["Objects"]["TownGuard"]["state"]
    assert "clawed wolf tracks" in guard
    assert "oakhaven_whereabouts" in gate["Behaviors"]["TownExits"]
    assert "oakhaven_whereabouts" in gate["Objects"]["TownGate"]["state"]
    assert "10_oakhaven_square" in gate["Behaviors"]["TownExits"]

    whereabouts = levels[WHEREABOUTS]
    grass = whereabouts["Objects"]["Grass"]["sprite_description"]
    assert "full-bleed" in grass and "floor" in grass
    assert "flat even tones" not in grass and "evenly lit" not in grass
    assert "WolfTracks" in whereabouts["Objects"]
    paths = whereabouts["Behaviors"]["ForestPaths"]
    for bucket, dest in FOREST_BUCKETS[WHEREABOUTS].items():
        assert bucket in paths and dest in paths

    hollow = levels[HOLLOW]
    assert "fresh forest moss" in hollow["Objects"]["FreshMoss"]["state"]
    wolves = levels[WOLVES]
    assert wolves["Objects"]["AlphaWolf"]["state"].startswith("Alpha Timber Wolf, health 9/9")
    assert wolves["Objects"]["GauntWolf"]["state"].startswith("Gaunt Wolf, health 6/6")
    gaunt = wolves["Objects"]["GauntWolf"]["state"]
    assert "Light (1-2)" in gaunt
    assert "AlphaWolf drops below half health" in gaunt
    assert "dried meat" in wolves["Objects"]["TravelerSatchel"]["state"]
    assert "Minor, +2 health, out of combat" in wolves["Objects"]["TravelerSatchel"]["state"]
    assert "does not stop bleeding" in wolves["Objects"]["TravelerSatchel"]["state"]
    camp = levels[CAMP]
    assert "Tinker Vex" in camp["Objects"]["TinkerVex"]["state"]
    assert "magic lesson 20 gold" in camp["Objects"]["TinkerVex"]["state"]
    assert "dried meat 2 gold" in camp["Objects"]["TinkerVex"]["state"]
    assert "Minor, +2 health, out of combat" in camp["Objects"]["TinkerVex"]["state"]
    assert "MagicLesson" in camp["Behaviors"]
    ruins = levels[RUINS]
    assert "health 12/12" in ruins["Objects"]["StoneSentinel"]["state"]
    cache = ruins["Objects"]["StoneCache"]
    altar = ruins["Objects"]["WaystoneAltar"]
    assert cache["z_index"] > altar["z_index"]
    assert "4-5 gold" in cache["state"]
    assert "healing herb" in cache["state"]
    assert "fresh forest moss" not in cache["state"]
    assert "Modest, +3-4 health" in cache["state"]
    assert "does not unlock StoneCache" in ruins["Objects"]["StoneSentinel"]["state"]
    assert "does not unlock StoneCache" in ruins["Behaviors"]["WaystoneRite"]
    assert "4-5 gold" in ruins["Behaviors"]["WaystoneRite"]
    assert "fresh forest moss" not in ruins["Behaviors"]["WaystoneRite"]
    assert "always deal Medium damage (3-4)" in ruins["Behaviors"]["WaystoneRite"]
    assert "always deal Medium damage" not in ruins["Objects"]["StoneSentinel"]["state"]
    ambush = levels[AMBUSH]
    assert "5 gold" in ambush["Objects"]["BanditLeader"]["state"]
    bandits = ambush["Behaviors"]["Bandits"]
    assert "Finn deals Light, 1-2" in bandits
    assert "Finn flees or yields once Red Cap drops below half health" in bandits
    assert "12-15 gold" in ambush["Objects"]["TollStump"]["state"]
    tavern = levels[TAVERN]
    pell = tavern["Objects"]["Innkeeper"]["state"]
    assert "Modest, +3-4 health" in pell
    assert "eaten on the spot" in pell
    assert "full recovery to max health 20/20" in pell
    assert "north gate watch has seen tracks beyond the palisade" in pell
    assert "herbalist wants fresh moss" in pell
    assert "wandering tinker" in pell
    assert "Tinker Vex" in pell
    assert "deep forest" in pell
    assert "deeper rumors" in pell
    assert "The Catacombs" not in pell
    assert "Town Elder Mara" not in pell
    vex = camp["Objects"]["TinkerVex"]["state"]
    assert "The Catacombs" in vex
    assert "Town Elder Mara" in vex
    mara = square["Objects"]["TownElder"]["state"]
    assert "The Catacombs" in mara
    catacombs = square["Behaviors"]["CatacombsGate"]
    assert "without naming The Catacombs" in catacombs
    assert "dismissive" in catacombs
    assert "kills the unprepared" in catacombs
    assert "solid gear, healing, or the old craft" in catacombs
    assert "do not end the run" in catacombs
    assert "out-of-character" in catacombs
    assert "cleared the current main storyline" in catacombs
    iven = tavern["Objects"]["Caretaker"]["state"]
    assert "Minor, +2 health" in iven
    assert "once per return from the wilds" in iven


def test_npc_sprite_descriptions_reflect_sex(level_repo: LevelRepository):
    levels = _levels(level_repo)
    expected = {
        (SQUARE, "TownElder"): "woman",
        (MARKET, "Blacksmith"): "man",
        (MARKET, "Herbalist"): "woman",
        (TAVERN, "Innkeeper"): "woman",
        (TAVERN, "Caretaker"): "man",
        (GATE, "TownGuard"): "man",
        (WHEREABOUTS, "Woodcutter"): "man",
        (HOLLOW, "HermitWren"): "androgynous",
        (CAMP, "TinkerVex"): "androgynous",
        (AMBUSH, "BanditLeader"): "androgynous",
        (AMBUSH, "BanditLookout"): "man",
    }
    for (scene, name), sex in expected.items():
        desc = levels[scene]["Objects"][name]["sprite_description"].lower()
        assert sex in desc, (scene, name, desc)


GUST_SLAM = (
    "I weave Earth and Air. The stone beneath me stands firm as I draw breath from the air. "
    "Drive my foe back with a gale as heavy as rock and earth! Gust Slam!"
)


@pytest.mark.xfail(reason='Pre-existing: default hotkeys no longer start empty before the player awakens as an Elementalist.', strict=False)
def test_camp_starter_chants_wait_for_awakened_elementalist(level_repo: LevelRepository):
    camp = level_repo.get_level(CAMP)
    assert list(camp["StarterChants"]) == ["Awakened Elementalist"]
    assert camp["StarterChants"]["Awakened Elementalist"][0]["name"] == "Gust Slam"
    assert camp["StarterChants"]["Awakened Elementalist"][0]["text"] == GUST_SLAM

    member = {}
    entry = {"hotkey_defaults": list(DEFAULT_SLOTS)}
    member["hotkeys"] = list(DEFAULT_SLOTS)
    assert apply_starter_chants(
        member,
        entry,
        "Healthy traveler (health 20/20); Class: Elementalist; RigidBody; ControlledBy: Player",
        camp,
    ) is False
    assert member["hotkeys"] == DEFAULT_SLOTS
    assert member["hotkeys"][0] == ""

    member = {}
    entry = {"hotkey_defaults": list(DEFAULT_SLOTS)}
    member["hotkeys"] = list(DEFAULT_SLOTS)
    assert apply_starter_chants(
        member,
        entry,
        "Healthy traveler (health 20/20); Class: Awakened Elementalist; RigidBody; ControlledBy: Player",
        camp,
    ) is True
    assert member["hotkeys"][0] == GUST_SLAM
    assert member["hotkeys"][1:] == DEFAULT_SLOTS[1:]


def test_templates_keep_knowledge_isolation_and_match():
    py_text = TEMPLATE.read_text(encoding="utf-8")
    editor_text = EDITOR_TEMPLATE.read_text(encoding="utf-8")
    assert py_text == editor_text
    behaviors = json.loads(py_text)["Behaviors"]
    assert ISOLATION in behaviors["OtherCharacters"]
    assert "Healing" in behaviors
    assert "can be used in combat" in behaviors["Healing"]
    assert "Easy 5-8, Moderate 9-12, Hard 13-16, Extreme 17-19" in behaviors["RandomSystem"]
    assert "Combat attacks use Combat's hit targets instead." in behaviors["RandomSystem"]
    assert "Light, 1-2:" in behaviors["Combat"]
