"""The chant magic rules, now carried by the Magic Template (the Chant Prototype rooms are archived)."""
import json
from pathlib import Path

from core.api.behaviors_validation import MAX_RULE_COUNT
from core.levels import LevelRepository
from core.levels.patch import validate_level_dict

LEVELS_DIR = Path(__file__).resolve().parents[1] / "levels"
MAGIC = "98_magic_template"
CHANT_RULES = ["ClassPick", "Chant", "Braids", "Noise", "Fizzle", "SpellPower", "RangedActions"]


def _load(name):
    return json.loads((LEVELS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def test_magic_template_loads_validates_and_has_the_chant_rules():
    repo = LevelRepository(str(LEVELS_DIR))
    level = _load(MAGIC)
    assert repo.get_level(MAGIC) is not None
    validate_level_dict(level)
    assert len(level["Behaviors"]) <= MAX_RULE_COUNT
    for rule in CHANT_RULES:
        assert rule in level["Behaviors"]
    assert "TwoActions" not in level["Behaviors"]


def test_the_chant_prototype_rooms_are_archived():
    repo = LevelRepository(str(LEVELS_DIR))
    for name in ["chant_prototype", "chant_medusa", "chant_west", "chant_east", "chant_exit"]:
        assert not (LEVELS_DIR / f"{name}.json").exists()
        assert (LEVELS_DIR / "archive" / f"{name}.json").exists()
        assert repo.get_level(name) is None


def test_the_class_is_stored_in_the_body_state_and_starts_unset():
    body = _load(MAGIC)["Objects"]["PlayerBody"]["state"]
    assert "Class: none" in body and "ControlledBy: Player" in body


def test_chants_need_true_metaphors_and_the_effect_comes_from_the_chant():
    level = _load(MAGIC)
    assert sorted(level["StarterChants"]) == ["Artificer", "Daynight mage", "Elementalist"]
    b = level["Behaviors"]
    assert "Every property, quality, or action the chant attributes to something in the scene must be literally true of it right now, not just that the object exists; never use figurative, emotional, or idiomatic descriptions of the scene. Only the step from those real facts to the new effect is metaphorical. Even one untrue description of the scene breaks the entire spell." in b["Fizzle"]
    assert "it only labels the effect, which is only what the chant's metaphors imply." in b["Chant"]
    assert "does what its name says" not in b["Chant"]
    assert "memorized" not in b["ClassPick"]
