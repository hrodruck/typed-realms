"""(prototype) Glowcap Grove and the one-way d20 exits between forest scenes."""

from __future__ import annotations

import re

from core.api.behaviors_validation import validate_behaviors_dict
from core.api.level_validation import validate_level_structure
from core.api.models import LevelApplyRequest
from core.levels import LevelRepository
from core.levels.dungeon import level_links

GROVE, BRAMBLE = "09_glowcap_grove", "08_bramble_hollow"


def test_grove_loads_links_and_stays_flat_lit(level_repo: LevelRepository):
    data = level_repo.get_level(GROVE)
    validate_behaviors_dict(data["Behaviors"])
    validate_level_structure(LevelApplyRequest(level_name=GROVE, **data), require_name=True)
    placed = [p.strip() for row in data["Grid"] for cell in row for p in cell.split(";")]
    assert all(p in data["Objects"] for p in placed)
    assert placed.count("PlayerBody") == 1 and placed.count("Trunk") == 2 and placed.count("GroveExit") == 1
    assert not data.get("Entrypoint")
    blob = " ".join(o["sprite_description"] for o in data["Objects"].values()).lower()
    assert not re.search(r"direction|from the (left|right|north|south|east|west)|casting|shadow cast", blob)
    levels = {n: level_repo.get_level(n) for n in (GROVE, BRAMBLE)}
    links = level_links(levels)
    assert GROVE in links[BRAMBLE] and BRAMBLE in links[GROVE]
    assert GROVE not in data["Behaviors"]["GroveExit"]


def test_bramble_path_and_stag(level_repo: LevelRepository):
    data = level_repo.get_level(BRAMBLE)
    assert data["Objects"]["ForestPath"]["in_grid"] is False
    assert "/skip" in data["Behaviors"]["PathOpens"] and "HasWon" not in data["Behaviors"]["StagYields"]
    assert "health 9/9" in data["Objects"]["Stag"]["state"]
    assert "strike 3 times" in data["Behaviors"]["Combat"]
