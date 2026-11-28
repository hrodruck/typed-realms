"""Sunken Refectory: pantry, wine vault, bell nave, and the falling walk."""

# Archived level(s): loaded from levels/archive/, not published.

from core.api.behaviors_validation import validate_behaviors_dict
from core.levels import LevelRepository

PANTRY = "02_keepers_pantry"
WINE = "02_wine_vault"
NAVE = "02_bell_nave"
WALK = "02_gate_walk"
ROOMS = (PANTRY, WINE, NAVE, WALK)


def _names(cell: str) -> list[str]:
    return [part.strip() for part in cell.split(";") if part.strip()]


def test_four_rooms_load_and_none_is_an_entrypoint(archive_repo: LevelRepository):
    catalog = {entry["name"]: entry for entry in archive_repo.list_catalog()}
    for name in ROOMS:
        data = archive_repo.get_level(name)
        assert data is not None, name
        validate_behaviors_dict(data["Behaviors"])
    # The pantry was taken out of the play picker in 837831b.
    assert catalog[PANTRY]["entrypoint"] is False
    assert catalog[WINE]["entrypoint"] is False
    assert catalog[NAVE]["entrypoint"] is False
    assert catalog[WALK]["entrypoint"] is False


def test_grids_are_10x10_and_names_exist(archive_repo: LevelRepository):
    for name in ROOMS:
        data = archive_repo.get_level(name)
        grid = data["Grid"]
        objects = data["Objects"]
        assert len(grid) == 10, name
        assert all(len(row) == 10 for row in grid), name
        for row in grid:
            for cell in row:
                for token in _names(cell):
                    assert token in objects, f"{name}: {token}"


def test_room_set_pieces_are_on_the_grid(archive_repo: LevelRepository):
    wine = archive_repo.get_level(WINE)["Grid"]
    assert _names(wine[5][9]) == ["Floor", "CaskWorm", "EastStair"]
    assert "RedCask" in _names(wine[2][2])
    assert "VinegarCask" in _names(wine[3][7])
    assert "BottleCask" in _names(wine[4][4])

    nave = archive_repo.get_level(NAVE)["Grid"]
    assert "Pit" in _names(nave[4][5])
    assert "CrackedBell" in _names(nave[2][2])
    assert "WholeBell" in _names(nave[2][7])
    assert "Castellan" in _names(nave[7][7])

    walk = archive_repo.get_level(WALK)
    assert "row 3" in walk["Behaviors"]["Ceiling"]
    assert "column 3 is Rubble1" in walk["Behaviors"]["Ceiling"]
    assert "column 7 is Rubble5" in walk["Behaviors"]["Ceiling"]
    assert _names(walk["Grid"][3][7]) == ["Floor", "GateWheel"]
    assert _names(walk["Grid"][3][9]) == ["Floor", "Portcullis"]


def test_doors_chain_and_only_the_street_is_a_win(archive_repo: LevelRepository):
    pantry = archive_repo.get_level(PANTRY)["Behaviors"]["ExitDoor"]
    wine = archive_repo.get_level(WINE)["Behaviors"]
    nave = archive_repo.get_level(NAVE)["Behaviors"]
    walk = archive_repo.get_level(WALK)["Behaviors"]

    assert "02_wine_vault" in pantry
    assert "HasWon true" not in pantry
    assert "PlayerBody and Inventory" in pantry

    assert "02_bell_nave" in wine["EastStair"]
    assert "02_keepers_pantry" in wine["NorthDoor"]
    assert "PlayerBody and Inventory" in wine["EastStair"]
    assert "PlayerBody and Inventory" in wine["NorthDoor"]

    assert "02_gate_walk" in nave["EastGate"]
    assert "02_wine_vault" in nave["WestDoor"]
    assert "PlayerBody and Inventory" in nave["EastGate"]

    assert "02_bell_nave" in walk["WestDoor"]
    assert "PlayerBody and Inventory" in walk["WestDoor"]
    assert "HasWon true" in walk["Portcullis"]
    assert "HasWon true" not in wine["EastStair"]
    assert "HasWon true" not in nave["EastGate"]
