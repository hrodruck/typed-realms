"""Grampa's Clearing: a goal-less 3x3 farm without boundary walls, plus the house (10 scenes, one entry)."""

import pytest
from pathlib import Path

from core.api.behaviors_validation import validate_behaviors_dict
from core.api.level_validation import validate_level_structure
from core.api.models import LevelApplyRequest
from core.levels import LevelRepository
from core.levels.dungeon import DUNGEON_MAX_LEVELS, level_links, reachable_from
from core.levels.repository import ARCHIVE_DIRNAME

HOME = "04_grampas_clearing"
HOUSE = "clearing_house"
# (row, col) on the 3x3 map -> scene
MAP = {
    (0, 0): "clearing_nw", (0, 1): "clearing_n", (0, 2): "clearing_ne",
    (1, 0): "clearing_w", (1, 1): HOME, (1, 2): "clearing_e",
    (2, 0): "clearing_sw", (2, 1): "clearing_s", (2, 2): "clearing_se",
}
SCENES = list(MAP.values()) + [HOUSE]
STEPS = {"North": (-1, 0), "East": (0, 1), "South": (1, 0), "West": (0, -1)}


@pytest.fixture
def clearing_repo() -> LevelRepository:
    """The Clearing scenes live in levels/archive/ and are not in the published catalog."""
    return LevelRepository(str(Path("levels") / ARCHIVE_DIRNAME))


def _levels(repo: LevelRepository) -> dict:
    return {name: repo.get_level(name) for name in SCENES}


def _names(cell: str) -> list[str]:
    return [p.strip() for p in cell.split(";") if p.strip()]


def _placed(data: dict) -> list[str]:
    return [t for row in data["Grid"] for cell in row for t in _names(cell)]


def test_every_scene_loads_and_validates(clearing_repo: LevelRepository):
    for name, data in _levels(clearing_repo).items():
        assert data is not None, name
        validate_behaviors_dict(data["Behaviors"])
        validate_level_structure(LevelApplyRequest(level_name=name, **data), require_name=True)
        placed = _placed(data)
        assert set(placed) <= set(data["Objects"]), name
        assert placed.count("PlayerBody") == 1, name
        assert len(set(placed)) >= 20, f"{name} should be full of things"


def test_ten_scenes_one_entry_and_the_map_is_connected(clearing_repo: LevelRepository):
    levels = _levels(clearing_repo)
    links = level_links(levels)
    assert len(SCENES) == 10 and len(SCENES) <= DUNGEON_MAX_LEVELS
    assert reachable_from(HOME, links) == set(SCENES)
    assert [n for n, d in levels.items() if d["Entrypoint"]] == [HOME]
    assert links[HOUSE] == {HOME}
    for (r, c), name in MAP.items():
        expected = {MAP[(r + dr, c + dc)] for dr, dc in STEPS.values() if (r + dr, c + dc) in MAP}
        if name == HOME:
            expected.add(HOUSE)
        assert links[name] == expected, name


def test_outdoor_scenes_have_no_walls_and_forest_only_on_the_outer_ring(clearing_repo: LevelRepository):
    levels = _levels(clearing_repo)
    for (r, c), name in MAP.items():
        data = levels[name]
        assert "Wall" not in data["Objects"] and ("CabinWall" in data["Objects"]) == (name == HOME), name
        forest_sides = {"North": r == 0, "South": r == 2, "West": c == 0, "East": c == 2}
        placed = _placed(data)
        assert ("DeepForest" in placed) == any(forest_sides.values()), name
        assert ("DeepForest" in data["Behaviors"]) == any(forest_sides.values()), name
        for side, (dr, dc) in STEPS.items():
            assert (f"{side}Edge" in placed) == ((r + dr, c + dc) in MAP), (name, side)
    assert "CabinWall" in levels[HOUSE]["Objects"]


def test_it_is_a_toy_with_no_ending(clearing_repo: LevelRepository):
    for name, data in _levels(clearing_repo).items():
        assert "LossCondition" not in data["Behaviors"] and "Endings" not in data["Behaviors"], name
        assert "never set HasEnded, HasWon or HasLost" in data["Behaviors"]["Toy"], name
        assert not any("HasWon true" in v for v in data["Behaviors"].values()), name


def test_grampa_porch_house_and_outhouse(clearing_repo: LevelRepository):
    levels = _levels(clearing_repo)
    home = levels[HOME]
    assert "Grampa" in _placed(home) and "Grampa" in home["Behaviors"]
    assert "Porch" in _placed(home) and "HouseDoor" in _placed(home)
    assert "'clearing_house'" in home["Behaviors"]["HouseDoor"]
    house = levels[HOUSE]["Objects"]
    for need in ("GrampasBed", "YourBed", "Stove", "KitchenTable", "Hearth", "YourChest", "HouseDoor"):
        assert need in house, need
    assert sum(_placed(d).count("Outhouse") > 0 for d in levels.values()) == 1
    assert "Outhouse" in _placed(levels["clearing_sw"])


GEMS = {  # gem -> (scene it starts in, object it hides in; None: inside the Present)
    "NapGem": (HOUSE, None),
    "StoveGem": (HOME, "Mailbox"),
    "CrowGem": ("clearing_w", "ChickenCoop"),
    "HiveGem": ("clearing_ne", "PicnicBasket"),
    "BucketGem": ("clearing_s", "Haystack"),
}


def test_birthday_present_holds_the_first_gem(clearing_repo: LevelRepository):
    levels = _levels(clearing_repo)
    assert "birthday" in levels[HOME]["InitialMessage"]
    grampa = levels[HOME]["Behaviors"]["Grampa"]
    assert "present under the player's bed" in grampa and "says it again" in grampa
    assert "egg hunt" in grampa and "hint" in grampa
    house = levels[HOUSE]
    # The present lies hidden on a bed cell and holds the first gem; that gem is not in the grid.
    cells = [c for row in house["Grid"] for c in row if "Present" in _names(c)]
    assert len(cells) == 1 and "YourBed" in _names(cells[0])
    assert house["Objects"]["Present"]["z_index"] < 10 and house["Objects"]["Present"]["state"].startswith("hidden")
    assert house["Objects"]["NapGem"]["in_grid"] is False
    assert "NapGem" in house["Behaviors"]["Present"]
    assert all("Spellbook" not in d["Objects"] and "Spellbook" not in d["Behaviors"] for d in levels.values())


def test_four_more_gems_are_hidden_in_different_scenes(clearing_repo: LevelRepository):
    levels = _levels(clearing_repo)
    assert len({scene for scene, _ in GEMS.values()}) == len(GEMS)
    for gem, (scene, host) in GEMS.items():
        spec = levels[scene]["Objects"][gem]
        assert "etched with '" in spec["state"] and "20/20 charges" in spec["state"], gem
        assert "gemstone" in spec["sprite_description"] and "three-quarter" not in spec["sprite_description"] and "colors muted" not in spec["sprite_description"]
        if host:
            cells = [_names(c) for row in levels[scene]["Grid"] for c in row if gem in _names(c)]
            assert len(cells) == 1 and host in cells[0], gem
            assert spec["z_index"] < 10 and spec["state"].startswith("hidden"), gem
        others = [n for n, d in levels.items() if n != scene and gem in d["Objects"]]
        assert not others, gem


def test_magic_and_fire_travel_with_the_player(clearing_repo: LevelRepository):
    levels = _levels(clearing_repo)
    first = {k: levels[HOME]["Behaviors"][k] for k in ("Gems", "Charges", "Casting", "Fire", "Routing")}
    for name, data in levels.items():
        for key, text in first.items():
            assert data["Behaviors"][key] == text, (name, key)  # every scene knows the same magic and fire
    gems = first["Gems"]
    examples = [l for l in gems.split("\n")[1:] if l.strip()]
    assert 4 <= len(examples) <= 6
    assert all("is direct" in l and "weaker" in l and "fails" in l for l in examples)
    for gem, (scene, _) in GEMS.items():  # calibration examples never use the realm's own concepts
        concept = levels[scene]["Objects"][gem]["state"].split("etched with '")[1].rsplit("';", 1)[0]
        assert concept not in gems, gem
    assert "20 charges" in first["Charges"] and "1-tick spell costs none" in first["Charges"]
    assert "up to 10" in first["Casting"] and "how weak the link is" in first["Casting"] and "ticks left" in first["Casting"] and "stop" in first["Casting"]


def test_a_burned_cabin_stays_ruins(clearing_repo: LevelRepository):
    levels = _levels(clearing_repo)
    cabin = levels[HOME]["Behaviors"]["Cabin"]
    assert "interior can never be entered again" in cabin
    assert "saves it from the ashes" not in cabin and "scorched" not in cabin
    assert "ruins" in levels[HOME]["Behaviors"]["HouseDoor"]
    assert "'04_grampas_clearing'" in levels[HOUSE]["Behaviors"]["HouseFire"]


TECHNICAL = ("one single item", "three-quarter", "top-down view", "seamless flat texture",
             "fills the whole frame", "edge to edge", "no border", "colors muted",
             "seen straight on", "seen from above", "seen from the front")


def test_sprite_descriptions_are_player_facing(clearing_repo: LevelRepository):
    textures = {"Grass", "Path", "Dirt", "Planks", "Porch", "CabinWall", "CabinWindow", "HouseDoor", "CabinRoof",
                "StoneWall", "ShallowWater", "DeepWater", "DeepForest", "NorthEdge", "EastEdge"}
    for name, data in _levels(clearing_repo).items():
        for obj, spec in data["Objects"].items():
            desc = spec.get("sprite_description")
            if not desc:
                continue
            low = desc.lower()
            assert all(p not in low for p in TECHNICAL), (name, obj, desc)
            if obj in textures:
                assert spec.get("fill_cell") is True, (name, obj)
                assert "grass" not in desc or obj in ("Grass", "NorthEdge", "EastEdge"), (name, obj)
    objects = _levels(clearing_repo)[HOME]["Objects"]
    assert objects["Path"]["sprite_description"] == "bare, trampled tan earth"  # no direction in the path
    assert "north" not in objects["Path"]["sprite_description"]
    assert objects["Grass"]["sprite_description"] == "short, soft pale green meadow grass"
    assert "stacked round logs" in objects["CabinWall"]["sprite_description"]
    assert "roof shingles" in objects["CabinRoof"]["sprite_description"]
    assert "Window" not in _levels(clearing_repo)[HOUSE]["Objects"]  # one window and one door tile, shared with the cabin


def test_grampa_has_a_plain_clue_for_every_hidden_gem(clearing_repo: LevelRepository):
    levels = _levels(clearing_repo)
    clues = levels[HOME]["Behaviors"]["GemClues"].lower()
    assert "GemClues" in levels[HOME]["Behaviors"]["Grampa"]
    words = {"Mailbox": "mailbox", "ChickenCoop": "chicken coop", "PicnicBasket": "picnic basket", "Haystack": "haystack"}
    for gem, (scene, host) in GEMS.items():
        if host:
            assert words[host] in clues, gem
