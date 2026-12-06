"""Grampa's Clearing: a goal-less 3x3 farm without boundary walls, plus the house (10 scenes, one entry)."""

from core.api.behaviors_validation import validate_behaviors_dict
from core.api.level_validation import validate_level_structure
from core.api.models import LevelApplyRequest
from core.levels import LevelRepository
from core.levels.dungeon import DUNGEON_MAX_LEVELS, level_links, reachable_from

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


def _levels(repo: LevelRepository) -> dict:
    return {name: repo.get_level(name) for name in SCENES}


def _names(cell: str) -> list[str]:
    return [p.strip() for p in cell.split(";") if p.strip()]


def _placed(data: dict) -> list[str]:
    return [t for row in data["Grid"] for cell in row for t in _names(cell)]


def test_every_scene_loads_and_validates(level_repo: LevelRepository):
    for name, data in _levels(level_repo).items():
        assert data is not None, name
        validate_behaviors_dict(data["Behaviors"])
        validate_level_structure(LevelApplyRequest(level_name=name, **data), require_name=True)
        placed = _placed(data)
        assert set(placed) <= set(data["Objects"]), name
        assert placed.count("PlayerBody") == 1, name
        assert len(set(placed)) >= 20, f"{name} should be full of things"


def test_ten_scenes_one_entry_and_the_map_is_connected(level_repo: LevelRepository):
    levels = _levels(level_repo)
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


def test_outdoor_scenes_have_no_walls_and_forest_only_on_the_outer_ring(level_repo: LevelRepository):
    levels = _levels(level_repo)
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


def test_it_is_a_toy_with_no_ending(level_repo: LevelRepository):
    for name, data in _levels(level_repo).items():
        assert "LossCondition" not in data["Behaviors"] and "Endings" not in data["Behaviors"], name
        assert "never set HasEnded, HasWon or HasLost" in data["Behaviors"]["Toy"], name
        assert not any("HasWon true" in v for v in data["Behaviors"].values()), name


def test_grampa_porch_house_and_outhouse(level_repo: LevelRepository):
    levels = _levels(level_repo)
    home = levels[HOME]
    assert "Grampa" in _placed(home) and "Grampa" in home["Behaviors"]
    assert "Porch" in _placed(home) and "HouseDoor" in _placed(home)
    assert "'clearing_house'" in home["Behaviors"]["HouseDoor"]
    house = levels[HOUSE]["Objects"]
    for need in ("GrampasBed", "YourBed", "Stove", "KitchenTable", "Hearth", "YourChest", "HouseDoor"):
        assert need in house, need
    assert sum(_placed(d).count("Outhouse") > 0 for d in levels.values()) == 1
    assert "Outhouse" in _placed(levels["clearing_sw"])


def _spells(levels: dict) -> dict:
    lines = [l for l in levels[HOME]["Behaviors"]["Spellbook"].split("\n")[1:] if l.strip()]
    return {l.split(":", 1)[0]: l for l in lines}


def test_birthday_present_and_spellbook(level_repo: LevelRepository):
    levels = _levels(level_repo)
    assert "birthday" in levels[HOME]["InitialMessage"]
    grampa = levels[HOME]["Behaviors"]["Grampa"]
    assert "present under the player's bed" in grampa and "says it again" in grampa
    house = levels[HOUSE]
    # The present lies hidden on a bed cell and holds the book; the book is not in the grid.
    cells = [c for row in house["Grid"] for c in row if "Present" in _names(c)]
    assert len(cells) == 1 and "YourBed" in _names(cells[0])
    assert house["Objects"]["Present"]["z_index"] < 10 and house["Objects"]["Present"]["state"].startswith("hidden")
    assert house["Objects"]["Spellbook"]["in_grid"] is False
    assert "Spellbook" in house["Behaviors"]["Present"]


def test_six_spells_share_words_and_have_no_clauses(level_repo: LevelRepository):
    spells = _spells(_levels(level_repo))
    assert list(spells) == ["Lantern", "Invisibility", "Burning", "Mimic", "Far Shout", "Air Walk"]
    words = {}
    for name, line in spells.items():
        incantation = line.split('"')[1].lower()
        assert " when " not in f" {incantation} " and " if " not in f" {incantation} ", name
        words[name] = {w.strip(",.") for w in incantation.split()}
    shared = {w for w in set().union(*words.values()) if sum(w in v for v in words.values()) > 1}
    assert {"small", "that", "thing", "go", "wake", "on"} <= shared


def test_magic_and_fire_travel_with_the_player(level_repo: LevelRepository):
    levels = _levels(level_repo)
    first = {k: levels[HOME]["Behaviors"][k] for k in ("Spellbook", "Casting", "Fire")}
    for name, data in levels.items():
        for key, text in first.items():
            assert data["Behaviors"][key] == text, (name, key)  # every scene knows the same magic and fire
        assert "never set HasEnded, HasWon or HasLost" in data["Behaviors"]["Toy"], name
    casting = first["Casting"]
    assert "Only a player carrying the Spellbook can cast" in casting and "fizzle" in casting and "no roll" in casting


def test_a_burned_cabin_stays_ruins(level_repo: LevelRepository):
    levels = _levels(level_repo)
    cabin = levels[HOME]["Behaviors"]["Cabin"]
    assert "interior can never be entered again" in cabin
    assert "saves it from the ashes" not in cabin and "scorched" not in cabin
    assert "ruins" in levels[HOME]["Behaviors"]["HouseDoor"]
    assert "'04_grampas_clearing'" in levels[HOUSE]["Behaviors"]["HouseFire"]


def test_tiles_are_seamless_muted_textures_and_props_are_single_items(level_repo: LevelRepository):
    textures = {"Grass", "Path", "Dirt", "Planks", "Porch", "CabinWall", "CabinWindow", "HouseDoor", "CabinRoof",
                "StoneWall", "ShallowWater", "DeepWater", "DeepForest", "NorthEdge", "EastEdge"}
    ground = {"Grass", "Path", "Dirt", "Mud", "Soil", "Sawdust", "Wheat", "Wildflowers",
              "Planks", "Dock", "FootBridge", "ShallowWater", "DeepWater",
              "NorthEdge", "EastEdge", "SouthEdge", "WestEdge"}
    for name, data in _levels(level_repo).items():
        for obj, spec in data["Objects"].items():
            desc = spec.get("sprite_description")
            if not desc:
                continue
            if obj in ground:
                assert "colors muted" in desc, (name, obj)
            else:
                assert "colors muted" not in desc, (name, obj)
            if obj in textures:
                assert spec.get("fill_cell") is True and "seamless flat texture" in desc, (name, obj)
                assert "grass" not in desc or obj in ("Grass", "NorthEdge", "EastEdge"), (name, obj)
            elif spec.get("fill_cell") is not True:
                assert "one single item" in desc, (name, obj)
    objects = _levels(level_repo)[HOME]["Objects"]
    assert objects["Path"]["sprite_description"].split(",")[0] == "bare trampled earth"  # no direction in the path
    assert "north" not in objects["Path"]["sprite_description"]
    assert "Window" not in _levels(level_repo)[HOUSE]["Objects"]  # one window and one door tile, shared with the cabin
