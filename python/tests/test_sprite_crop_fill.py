"""Tests for the one-time crop-to-fill of cached sprites (marker and skip logic)."""

import json

from PIL import Image, ImageDraw

from core.sprites import crop_fill
from core.sprites.sprite_manager import SpriteManager


def _padded_high(color=(130, 130, 130, 255), inset=40) -> Image.Image:
    """256px already-keyed sprite: solid rectangle inset on a transparent backdrop."""
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    ImageDraw.Draw(img).rectangle([inset, inset, 255 - inset, 255 - inset], fill=color)
    return img


def _write_pair(cache, key, high):
    high.save(cache / f"{key}_highres.png")
    SpriteManager._force_resize(high.copy(), 64).save(cache / f"{key}.png")


def _write_catalog(cache, entries):
    payload = {"version": 1, "entries": entries, "aliases": {}}
    (cache / "sprite_catalog.json").write_text(json.dumps(payload), encoding="utf-8")


def _opaque_ratio(img: Image.Image) -> float:
    px = img.load()
    n = sum(1 for y in range(img.height) for x in range(img.width) if px[x, y][3] > 0)
    return n / float(img.width * img.height)


def test_crop_fill_enlarges_padded_props_and_writes_marker(tmp_path):
    hero = _padded_high((40, 180, 50, 255), inset=48)
    floor = _padded_high((110, 110, 120, 255), inset=8)
    _write_pair(tmp_path, "Hero_1", hero)
    _write_pair(tmp_path, "Floor_2", floor)
    _write_catalog(
        tmp_path,
        {
            "Hero_1": {"object_name": "Hero", "description": "a goblin", "status": "ready"},
            "Floor_2": {
                "object_name": "Floor",
                "description": "gray stone dungeon floor",
                "status": "ready",
            },
        },
    )
    (tmp_path / "Broken_3.png").write_bytes(b"not a png")

    counts = crop_fill.run_crop_fill_once(tmp_path, pause=0)
    assert counts["bad"] == 1
    assert counts["changed"] >= 4
    assert counts["skipped"] == 0
    assert (tmp_path / crop_fill.MARKER_NAME).exists()

    names = sorted(p.name for p in tmp_path.iterdir())
    assert "Hero_1.png" in names and "Hero_1_highres.png" in names
    assert "Floor_2.png" in names and "Floor_2_highres.png" in names
    assert "Broken_3.png" in names and crop_fill.MARKER_NAME in names
    assert (tmp_path / "Broken_3.png").read_bytes() == b"not a png"

    hero_high = Image.open(tmp_path / "Hero_1_highres.png").convert("RGBA")
    floor_high = Image.open(tmp_path / "Floor_2_highres.png").convert("RGBA")
    assert hero_high.size == (256, 256)
    assert floor_high.size == (256, 256)
    # Prop keeps a transparent gutter; nearly full-frame art is full-bleed.
    assert 0.70 <= _opaque_ratio(hero_high) <= 0.90
    assert hero_high.getpixel((0, 0))[3] == 0
    assert hero_high.getpixel((128, 128))[:3] == (40, 180, 50)
    assert _opaque_ratio(floor_high) == 1.0
    assert floor_high.getpixel((0, 0)) == (110, 110, 120, 255)
    assert floor_high.getpixel((128, 128)) == (110, 110, 120, 255)

    # The 64px file is the nearest-neighbour derivative of the refit 256px file.
    hero_low = Image.open(tmp_path / "Hero_1.png").convert("RGBA")
    assert hero_low.tobytes() == SpriteManager._force_resize(hero_high.copy(), 64).tobytes()


def test_crop_fill_skips_fallback_tiles(tmp_path):
    _write_pair(tmp_path, "Missing_9", _padded_high())
    before = (tmp_path / "Missing_9_highres.png").read_bytes()
    _write_catalog(
        tmp_path,
        {
            "Missing_9": {
                "object_name": "Missing",
                "description": "unknown",
                "status": "fallback",
            }
        },
    )
    counts = crop_fill.run_crop_fill_once(tmp_path, pause=0)
    assert counts == {"processed": 0, "changed": 0, "bad": 0, "skipped": 1}
    assert (tmp_path / "Missing_9_highres.png").read_bytes() == before


def test_crop_fill_skips_when_marker_exists(tmp_path):
    _write_pair(tmp_path, "Hero_1", _padded_high())
    before = (tmp_path / "Hero_1_highres.png").read_bytes()
    (tmp_path / crop_fill.MARKER_NAME).write_text("done\n", encoding="utf-8")

    assert crop_fill.run_crop_fill_once(tmp_path, pause=0) is None
    assert (tmp_path / "Hero_1_highres.png").read_bytes() == before
    assert crop_fill.start_crop_fill_in_background(tmp_path) is None


def test_crop_fill_is_idempotent_across_runs(tmp_path):
    _write_pair(tmp_path, "Hero_1", _padded_high((40, 180, 50, 255)))
    _write_catalog(
        tmp_path,
        {"Hero_1": {"object_name": "Hero", "description": "a goblin", "status": "ready"}},
    )
    first = crop_fill.run_crop_fill_once(tmp_path, pause=0)
    assert first is not None and first["changed"] == 2
    after_first = (tmp_path / "Hero_1_highres.png").read_bytes()
    # A second forced pass (no marker) must not keep enlarging the sprite.
    (tmp_path / crop_fill.MARKER_NAME).unlink()
    second = crop_fill.crop_fill_cache(tmp_path, pause=0)
    assert second["changed"] == 0
    assert (tmp_path / "Hero_1_highres.png").read_bytes() == after_first


def test_crop_fill_background_start_respects_opt_out_and_runs(tmp_path, monkeypatch, capsys):
    _write_pair(tmp_path, "Hero_1", _padded_high())
    monkeypatch.setenv("SPRITE_REKEY_ON_STARTUP", "0")
    assert crop_fill.start_crop_fill_in_background(tmp_path) is None
    assert not (tmp_path / crop_fill.MARKER_NAME).exists()

    monkeypatch.setenv("SPRITE_REKEY_ON_STARTUP", "1")
    thread = crop_fill.start_crop_fill_in_background(tmp_path)
    assert thread is not None and thread.daemon
    thread.join(timeout=60)
    assert (tmp_path / crop_fill.MARKER_NAME).exists()
    assert "sprite crop-fill v1: processed=2 changed=2 bad=0 skipped=0" in capsys.readouterr().out
