"""The level template ships the standard behaviors, and the editor's copy matches it."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY_TEMPLATE = ROOT / "python" / "levels" / "99_level_template.json"
EDITOR_TEMPLATE = ROOT / "thin_godot" / "data" / "level_template.json"

STANDARD = [
    "ActionValidity",
    "TwoActions",
    "Movement",
    "RigidBody",
    "Joined",
    "SplitObjects",
    "HiddenStaysHidden",
    "Inventory",
    "OtherCharacters",
    "Combat",
    "Healing",
]


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_template_has_standard_behaviors_first():
    behaviors = _load(PY_TEMPLATE)["Behaviors"]
    assert list(behaviors)[: len(STANDARD)] == STANDARD
    for key in STANDARD:
        assert behaviors[key].strip()


def test_split_objects_rule_names_per_tile_object():
    rule = _load(PY_TEMPLATE)["Behaviors"]["SplitObjects"]
    assert "Floor_hole_3_4" in rule
    assert "Grid Delta" in rule and "Optional Object Updates" in rule


def test_editor_template_matches_server_template():
    assert _load(EDITOR_TEMPLATE) == _load(PY_TEMPLATE)
    assert PY_TEMPLATE.read_text(encoding="utf-8") == EDITOR_TEMPLATE.read_text(encoding="utf-8")


def test_template_random_system_uses_dc_ranges():
    rule = _load(PY_TEMPLATE)["Behaviors"]["RandomSystem"]
    assert "Easy 5-8, Moderate 9-12, Hard 13-16, Extreme 17-19" in rule
    assert "1 always fails, 20 always succeeds" in rule
    assert "Combat attacks use Combat's hit targets instead." in rule


def test_talking_door_sample_is_defined_but_not_placed():
    level = _load(PY_TEMPLATE)
    door = level["Objects"]["TalkingDoor"]
    assert door["in_grid"] is True and "joke" in door["state"]
    assert all("TalkingDoor" not in cell.split(";") for row in level["Grid"] for cell in row)


def test_unplaced_in_grid_object_passes_validation():
    from core.api.level_validation import validate_level_structure
    from core.api.models import LevelApplyRequest

    level = _load(PY_TEMPLATE)
    level["level_name"] = "template_check"
    validate_level_structure(LevelApplyRequest(**level), require_name=True)
