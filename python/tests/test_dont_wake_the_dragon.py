"""Don't Wake the Dragon: a one-room entrypoint with named, numbered endings."""

from core.api.behaviors_validation import validate_behaviors_dict
from core.api.level_validation import validate_level_structure
from core.api.models import LevelApplyRequest
from core.levels import LevelRepository

LEVEL = "02_dont_wake_the_dragon"


def _names(cell: str) -> list[str]:
    return [p.strip() for p in cell.split(";") if p.strip()]


def test_loads_validates_and_is_an_entrypoint(level_repo: LevelRepository):
    data = level_repo.get_level(LEVEL)
    assert data is not None
    validate_behaviors_dict(data["Behaviors"])
    validate_level_structure(LevelApplyRequest(level_name=LEVEL, **data), require_name=True)
    catalog = {e["name"]: e for e in level_repo.list_catalog()}
    assert catalog[LEVEL]["entrypoint"] is True
    assert data["InitialMessage"] == "A dragon is asleep on a pile of gold. The door is right there. Take some gold. Don't wake it."


def test_grid_uses_known_objects_once(level_repo: LevelRepository):
    data = level_repo.get_level(LEVEL)
    placed = [t for row in data["Grid"] for cell in row for t in _names(cell)]
    assert all(t in data["Objects"] for t in placed)
    for name in ("PlayerBody", "Dragon", "Sheep", "Crown", "Egg", "Door", "Crack"):
        assert placed.count(name) == 1


def test_endings_are_numbered_and_allow_unlisted_ones(level_repo: LevelRepository):
    endings = level_repo.get_level(LEVEL)["Behaviors"]["Endings"]
    assert "Ending ???:" in endings and "There are other ways out." in endings
    assert "1. The Quiet Thief" in endings
    for n in range(2, 8):
        assert f"\n{n}. " in endings
