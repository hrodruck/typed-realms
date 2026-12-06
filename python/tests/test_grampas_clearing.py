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
        assert "Wall" not in data["Objects"] and "LogWall" not in data["Objects"], name
        forest_sides = {"North": r == 0, "South": r == 2, "West": c == 0, "East": c == 2}
        placed = _placed(data)
        assert ("DeepForest" in placed) == any(forest_sides.values()), name
        assert ("DeepForest" in data["Behaviors"]) == any(forest_sides.values()), name
        for side, (dr, dc) in STEPS.items():
            assert (f"{side}Edge" in placed) == ((r + dr, c + dc) in MAP), (name, side)
    assert "LogWall" in levels[HOUSE]["Objects"]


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
    for need in ("GrampasBed", "YourBed", "Stove", "KitchenTable", "Hearth", "YourChest", "FrontDoor"):
        assert need in house, need
    assert sum(_placed(d).count("Outhouse") > 0 for d in levels.values()) == 1
    assert "Outhouse" in _placed(levels["clearing_sw"])
