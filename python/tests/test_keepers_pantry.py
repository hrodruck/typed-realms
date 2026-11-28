"""Keeper's pantry: a loadable entrypoint with a barred door and a toll."""

# Archived level(s): loaded from levels/archive/, not published.

from core.api.behaviors_validation import validate_behaviors_dict
from core.levels import LevelRepository

LEVEL = "02_keepers_pantry"


def _names(cell: str) -> list[str]:
    return [part.strip() for part in cell.split(";") if part.strip()]


def test_pantry_loads_and_is_not_an_entrypoint(archive_repo: LevelRepository):
    data = archive_repo.get_level(LEVEL)
    assert data is not None
    validate_behaviors_dict(data["Behaviors"])
    catalog = {entry["name"]: entry for entry in archive_repo.list_catalog()}
    # Taken out of the play picker in 837831b.
    assert catalog[LEVEL]["entrypoint"] is False


def test_pantry_grid_matches_objects(archive_repo: LevelRepository):
    data = archive_repo.get_level(LEVEL)
    grid = data["Grid"]
    objects = data["Objects"]
    assert len(grid) == 10
    assert all(len(row) == 10 for row in grid)
    for row in grid:
        for cell in row:
            for token in _names(cell):
                assert token in objects

    assert _names(grid[5][5]) == ["Floor", "PlayerBody"]
    assert _names(grid[8][5]) == ["Floor", "Imp"]
    assert _names(grid[9][5]) == ["Floor", "OakBar", "Exit"]
    assert "Ham" in _names(grid[2][2])
    assert "GrainSack" in _names(grid[2][7])
    assert objects["Rat"]["in_grid"] is False
    assert "pebble" in objects["Inventory"]["state"]
    assert "blocking" in objects["Imp"]["state"]

    bar = (9, 5)
    adjacent_floors = []
    for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (-1, 1), (1, -1), (1, 1)):
        y, x = bar[0] + dy, bar[1] + dx
        if not (0 <= y < 10 and 0 <= x < 10):
            continue
        names = _names(grid[y][x])
        if "Floor" in names and "Wall" not in names:
            adjacent_floors.append((y, x, names))
    assert adjacent_floors == [(8, 5, ["Floor", "Imp"])]
