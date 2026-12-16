"""The Chant Prototype realm: a copy of the One Tool rooms with the chant rules instead of summoning."""
import json
from pathlib import Path

from core.api.behaviors_validation import MAX_RULE_COUNT
from core.levels import LevelRepository
from core.levels.dungeon import dungeon_entrypoints, level_links, merge_levels
from core.levels.patch import validate_level_dict

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"
ROOMS = ["chant_prototype", "chant_medusa", "chant_west", "chant_east", "chant_exit"]
CHANT_RULES = ["ClassPick", "Chant", "Braids", "Noise", "Fizzle", "SpellPower", "RangedActions"]


def _load(name):
    return json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def test_rooms_load_validate_and_have_no_summoning():
    repo = LevelRepository(str(LEVELS_DIR))
    for name in ROOMS:
        level = _load(name)
        assert repo.get_level(name) is not None
        validate_level_dict(level)
        assert len(level["Behaviors"]) <= MAX_RULE_COUNT
        text = json.dumps(level).lower()
        assert "summon" not in text and "one_tool" not in text
        for rule in CHANT_RULES:
            assert rule in level["Behaviors"]
    # every room carries the same chant rules
    first = _load(ROOMS[0])["Behaviors"]
    for name in ROOMS[1:]:
        assert all(_load(name)["Behaviors"][r] == first[r] for r in CHANT_RULES)


def test_the_realm_is_one_dungeon_with_its_own_entrypoint():
    levels = {n: _load(n) for n in ROOMS}
    assert [n for n, lvl in levels.items() if lvl.get("Entrypoint")] == ["chant_prototype"]
    for name in ROOMS:
        assert dungeon_entrypoints(name, levels) == ["chant_prototype"]
    links = level_links(levels)
    assert all(links[n] <= set(ROOMS) for n in ROOMS)


def test_the_class_is_stored_in_the_body_state_and_starts_unset():
    body = _load("chant_prototype")["Objects"]["PlayerBody"]["state"]
    assert "Class: none" in body and "ControlledBy: Player" in body


def test_every_chant_room_starts_with_a_sword():
    for name in ROOMS:
        assert _load(name)["Objects"]["Inventory"]["state"] == '["sword"]'


def test_chants_need_true_metaphors_and_the_effect_comes_from_the_chant():
    first = _load(ROOMS[0])
    for name in ROOMS:
        level = _load(name)
        assert "StarterChants" not in level
        b = level["Behaviors"]
        assert "A metaphor must fit the scene's real properties; a false one breaks its braid." in b["Fizzle"]
        assert "it only labels the effect, which is only what the chant's metaphors imply." in b["Chant"]
        assert "does what its name says" not in b["Chant"]
        assert b["ClassPick"] == first["Behaviors"]["ClassPick"] and "memorized" not in b["ClassPick"]
