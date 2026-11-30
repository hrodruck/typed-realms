"""Per-object fill_cell: level data, split copies, and the founders_gallery darkness overlay."""

import json
from pathlib import Path

from core.parser import ResponseParser

LEVELS = Path(__file__).resolve().parents[1] / "levels"
CLIENT_TEMPLATE = Path(__file__).resolve().parents[2] / "thin_godot" / "data" / "level_template.json"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_floor_and_wall_fill_the_cell_in_every_level_and_template():
    paths = sorted(LEVELS.glob("*.json")) + [CLIENT_TEMPLATE]
    for path in paths:
        objects = _load(path)["Objects"]
        for name in ("Floor", "Wall"):
            if name in objects:
                assert objects[name].get("fill_cell") is True, f"{path.name}:{name}"
        assert objects.get("PlayerBody", {}).get("fill_cell") is not True, path.name


def test_split_copy_inherits_fill_cell():
    parser = ResponseParser()
    level = {
        "objects": {"Floor": {"z_index": 10, "in_grid": True, "fill_cell": True, "state": "stone"}},
        "grid": [["Floor"] * 10 for _ in range(10)],
    }
    sections = {
        "object_updates": {
            "Floor_hole_3_4": {"z_index": 10, "in_grid": True, "state": "a hole", "sprite_description": "hole"},
            "Goblin": {"z_index": 200, "in_grid": True, "state": "angry", "sprite_description": "goblin"},
        },
    }
    objects = parser.process_response_data(level, sections)["current_objects"]
    assert objects["Floor_hole_3_4"]["fill_cell"] is True
    assert "fill_cell" not in objects["Goblin"]
    # A partial update to an existing object keeps the flag.
    objects = parser.process_response_data(
        {"objects": objects, "grid": level["grid"]},
        {"object_updates": {"Floor": {"state": "cracked"}}},
    )["current_objects"]
    assert objects["Floor"]["fill_cell"] is True


def test_gallery_darkness_overlay():
    data = _load(LEVELS / "founders_gallery.json")
    shade = data["Objects"]["DarkShade"]
    assert shade["fill_cell"] is True and shade["in_grid"] is True
    assert shade["z_index"] == 450 < data["Objects"]["PlayerBody"]["z_index"]
    rule = data["Behaviors"]["DarkShade"]
    assert rule == (
        "Each turn, add DarkShade to every Floor tile not within 1 tile of Brazier or a lit Torch, "
        "nor within 3 tiles of an active LightOrb, "
        "and remove it from tiles that are now lit. DarkShade is a visual overlay only; it does not block movement or interaction."
    )
    lights = [
        (r, c)
        for r, row in enumerate(data["Grid"])
        for c, cell in enumerate(row)
        if "Brazier" in cell.split(";")
    ]
    assert lights
    shaded = 0
    for r, row in enumerate(data["Grid"]):
        for c, cell in enumerate(row):
            parts = cell.split(";")
            lit = any(abs(r - lr) <= 1 and abs(c - lc) <= 1 for lr, lc in lights)
            if "DarkShade" in parts:
                shaded += 1
                assert "Floor" in parts and not lit, (r, c)
            elif "Floor" in parts:
                assert lit, (r, c)
    assert shaded > 0
