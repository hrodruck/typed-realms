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


def test_random_numbers_and_forest_batch_rules(level_repo: LevelRepository):
    import json
    from core.levels.layout import resets_on_visit
    from core.prompts.prompt_builder import generate_random_array

    assert len(generate_random_array()) == 30 and all(1 <= n <= 20 for n in generate_random_array())
    bramble, grove = level_repo.get_level(BRAMBLE), level_repo.get_level(GROVE)
    assert resets_on_visit(bramble) and resets_on_visit(grove) and not resets_on_visit({})
    for name in ("Crafting", "CraftingSize", "CraftingRoll", "CraftedItems"):
        assert bramble["Behaviors"][name] == grove["Behaviors"][name]
    for data in (bramble, grove):
        assert "A queued Move names its destination tile, and each tick covers up to 3 tiles toward it." in data["Behaviors"]["OneAction"]
        assert "Next Actions" in data["Behaviors"]["OneAction"]
        assert data["Objects"]["Inventory"]["state"] == '["short spear", "rope"]' and "level 5" in data["Objects"]["PlayerBody"]["state"]
    assert "TickCount" in grove["Objects"] and "BlueGrass" in grove["Behaviors"] and "Grass" in grove["Objects"]
    assert bramble["EachVisit"] == {"Reset": True} and "RandomStart" not in bramble["EachVisit"]
    for rule in ("PlayerBody", "Stag", "Stone", "Oak", "from RandomData", "9/9, Stalking", "4 tiles"):
        assert rule in bramble["Behaviors"]["Arrival"]
    assert "Poison" not in grove["Behaviors"] and "LatentMagic" in grove["Behaviors"]
    assert "poison" not in json.dumps(grove).lower() and "poison" not in json.dumps(bramble).lower()
    assert "latent magic" in grove["Behaviors"]["LatentMagic"] and "Every 3rd tick" in grove["Behaviors"]["LatentMagic"]
    assert "full Grid" in grove["Behaviors"]["Arrival"]


def test_bracket_rules_are_shared_and_check_wording_is_clear(level_repo: LevelRepository):
    import json
    from pathlib import Path

    bramble, grove = level_repo.get_level(BRAMBLE), level_repo.get_level(GROVE)
    for name in ("Brackets", "CraftingSize", "CraftingRoll", "CraftedItems"):
        assert bramble["Behaviors"][name] == grove["Behaviors"][name]
    b = grove["Behaviors"]
    assert "counter-DC 17–20" in b["Brackets"] and "Medium: 2–3 damage" in b["Brackets"]
    assert "small" not in b["CraftingSize"] and "Weapon" not in json.dumps([bramble, grove])
    assert "becomes its own object" in b["CraftedItems"] and "((n - 1) mod 4)" in b["CraftedItems"]
    combat = bramble["Behaviors"]["Combat"]
    assert "(see Brackets)" in combat and "- Medium: one-handed" in combat and "Light, 1" not in combat
    assert "a Heavy hit, 3 damage" in bramble["Behaviors"]["StagCharge"]
    assert "a Medium hit, 2 damage" in bramble["Behaviors"]["StagRear"]
    old = "As a rule of thumb, checks go from easy"
    for path in Path(__file__).resolve().parents[1].joinpath("levels").glob("*.json"):
        if path.name == "03_chess.json":
            continue
        text = path.read_text(encoding="utf-8")
        assert old not in text, path.name
    assert "it succeeds when the roll is at or above the target." in b["RandomSystem"]
    for data in (bramble, grove):
        assert "press Esc while typing" in data["PlayerInstructions"]
