"""The Founders' Lamp realm: Hall of Inspiration plus seven scenes, one entry, fair rooms."""

import json
from pathlib import Path

from core.api.behaviors_validation import VALUE_MAX_LEN, validate_behaviors_dict
from core.api.level_validation import validate_level_structure
from core.api.models import LevelApplyRequest
from core.levels import LevelRepository
from core.levels.dungeon import DUNGEON_MAX_LEVELS, level_links, reachable_from

HALL = "07_hall_of_inspiration"
REALM = {
    HALL: {"01_treasure_dungeon"},
    "01_treasure_dungeon": {"treasure_dungeon_level_2"},
    "treasure_dungeon_level_2": {"01_treasure_dungeon", "founders_cistern", "founders_gallery",
                                 "founders_ring", "treasure_dungeon_level_3"},
    "founders_cistern": {"treasure_dungeon_level_2"},
    "founders_gallery": {"treasure_dungeon_level_2"},
    "founders_ring": {"treasure_dungeon_level_2"},
    "treasure_dungeon_level_3": {"treasure_dungeon_level_2", "founders_lightwell"},
    "founders_lightwell": {"treasure_dungeon_level_3", HALL},
}
TEMPLATE = Path(__file__).resolve().parents[1] / "levels" / "99_level_template.json"
SPELLS = {"01_treasure_dungeon": "Mend", "founders_cistern": "FirmPath", "founders_gallery": "LightOrb",
          "founders_ring": "Blink", "treasure_dungeon_level_3": "Stoneskin"}


def _levels(repo: LevelRepository) -> dict:
    return {name: repo.get_level(name) for name in REALM}


def test_every_scene_validates_and_keeps_the_standard_rules(level_repo: LevelRepository):
    template = json.loads(TEMPLATE.read_text(encoding="utf-8"))["Behaviors"]
    for name, data in _levels(level_repo).items():
        validate_behaviors_dict(data["Behaviors"])
        validate_level_structure(LevelApplyRequest(level_name=name, **data), require_name=True)
        assert all(data["Behaviors"][k] == v for k, v in template.items() if k not in ("Routing", "TypingWindow")), name  # Routing is per room; TypingWindow is new in the template
        assert all(len(v) <= VALUE_MAX_LEN for v in data["Behaviors"].values()), name
        placed = {t.strip() for row in data["Grid"] for cell in row for t in cell.split(";") if t.strip()}
        assert placed <= set(data["Objects"]), (name, placed - set(data["Objects"]))
        assert sum(cell.split(";").count("PlayerBody") for row in data["Grid"] for cell in row) == 1, name


def test_realm_links_one_entry_and_fits_the_cap(level_repo: LevelRepository):
    levels = _levels(level_repo)
    links = level_links(levels)
    assert links == REALM
    assert reachable_from(HALL, links) == set(REALM)
    assert len(REALM) <= DUNGEON_MAX_LEVELS
    assert [n for n, d in levels.items() if d["Entrypoint"]] == [HALL]


def test_each_scene_has_one_hidden_thing_and_the_old_content_is_gone(level_repo: LevelRepository):
    for name, data in _levels(level_repo).items():
        if name == HALL:
            continue
        hidden = [k for k, o in data["Objects"].items() if str(o.get("state", "")).startswith("hidden")]
        assert len(hidden) == 1, (name, hidden)
        text = json.dumps(data).lower()
        for old in ("goblin", "spiderweb", "elevatedexit", "raisedfloortiles", "shovel"):
            assert old not in text, (name, old)


def test_casters_cast_the_spells_a_mage_can_copy(level_repo: LevelRepository):
    levels = _levels(level_repo)
    for name, spell in SPELLS.items():
        assert levels[name]["Behaviors"][spell].startswith(f"{spell} is a spell"), name


def test_embers_open_the_sanctum_and_the_lamp_wins_in_the_hall(level_repo: LevelRepository):
    levels = _levels(level_repo)
    assert "at least 2 Embers" in levels["treasure_dungeon_level_2"]["Behaviors"]["SanctumDoor"]
    for name, ember in (("founders_cistern", "Cistern Ember"), ("founders_gallery", "Gallery Ember"),
                        ("founders_ring", "Ring Ember")):
        assert ember in json.dumps(levels[name]["Behaviors"]), name
    assert "\"Lamp\" to Inventory.state" in levels["treasure_dungeon_level_3"]["Behaviors"]["Lamp"]
    niche = levels[HALL]["Behaviors"]["LampNiche"]
    assert "HasWon true" in niche and "\"Lamp\" in Inventory.state" in niche
    assert levels[HALL]["Grid"][0][4] == "Wall;LampNiche"


def test_only_the_hall_exit_lists_persistency_keys(level_repo: LevelRepository):
    for name, data in _levels(level_repo).items():
        has_keys = any("PersistencyKeys" in v for v in data["Behaviors"].values())
        assert has_keys == (name == HALL), name


def test_founders_well_is_visible_beside_the_coins(level_repo: LevelRepository):
    data = level_repo.get_level("01_treasure_dungeon")
    well = data["Objects"]["FoundersWell"]
    coins = data["Objects"]["OfferingCoins"]
    assert well["in_grid"] and (well.get("sprite_description") or "").strip()
    assert "well" in well["sprite_description"].lower()
    well_cells, coin_cells = [], []
    for r, row in enumerate(data["Grid"]):
        for c, cell in enumerate(row):
            names = {t.strip() for t in cell.split(";") if t.strip()}
            if "FoundersWell" in names:
                well_cells.append((r, c))
                assert "OfferingCoins" not in names
            if "OfferingCoins" in names:
                coin_cells.append((r, c))
    assert len(well_cells) == 1 and len(coin_cells) == 1
    (wr, wc), (cr, cc) = well_cells[0], coin_cells[0]
    assert max(abs(wr - cr), abs(wc - cc)) == 1
    assert coins["in_grid"] and "rim" in coins["state"].lower()


def test_balance_wording(level_repo: LevelRepository):
    levels = _levels(level_repo)
    assert levels["treasure_dungeon_level_3"]["Behaviors"]["WardenJudgment"].endswith(
        'To a Warrior, "Face me, or kneel" is a challenge to fight.')
    assert "destroying the Spellbook" in levels["treasure_dungeon_level_3"]["Behaviors"]["Routing"]
    echo = levels["founders_gallery"]["Behaviors"]["OrrinEcho"]
    assert "not yet seen" in echo and 'translucent memory of Orrin; seen' in echo
    assert levels["founders_gallery"]["Objects"]["OrrinEcho"]["state"] == (
        "translucent memory of Orrin; not yet seen")
    assert "casts FirmPath" in levels["founders_cistern"]["Behaviors"]["OrrinEcho"]
    ladder = levels["founders_lightwell"]["Behaviors"]["ServantsLadder"]
    assert "the Hush cannot follow, and treasure does not slow the climb." in ladder
    shaft = levels["founders_lightwell"]["Behaviors"]["Shaft"]
    assert shaft.startswith("A body needs solid footing; Void and gaps have none.")
    assert "too windy to fly up or down" in shaft
    assert "over anything" in levels["founders_cistern"]["Behaviors"]["FirmPath"]
    routing = levels["founders_lightwell"]["Behaviors"]["Routing"]
    assert "flying over a gap" in routing
    assert "using ServantsLadder or FirmPath" in routing
    assert "destroying the Spellbook" in routing
    assert "PartWater" not in json.dumps(levels["founders_cistern"])
