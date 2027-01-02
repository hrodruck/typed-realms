"""Tests for the one-time magenta re-key of cached sprites (marker and skip logic)."""

from PIL import Image, ImageDraw

from core.sprites import rekey
from core.sprites.sprite_manager import SpriteManager


def _fringed_high() -> Image.Image:
    """256px keyed sprite: gray disc with a one-pixel magenta-tinted rim, transparent outside."""
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse([40, 40, 215, 215], fill=(130, 130, 130, 255))
    ring = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    ImageDraw.Draw(ring).ellipse([39, 39, 216, 216], fill=(255, 255, 255, 255))
    px, rpx = img.load(), ring.load()
    for y in range(256):
        for x in range(256):
            if px[x, y][3] == 0 and rpx[x, y][3] == 255:
                px[x, y] = (150, 105, 150, 255)  # anti-aliased rim: gray mixed with magenta
    return img


def _purple_high() -> Image.Image:
    img = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse([40, 40, 215, 215], fill=(100, 50, 160, 255))
    return img


def _write_pair(cache, key, high):
    high.save(cache / f"{key}_highres.png")
    SpriteManager._force_resize(high.copy(), 64).save(cache / f"{key}.png")


def _rim_spill(img: Image.Image) -> int:
    px = img.load()
    return sum(
        1
        for y in range(img.height)
        for x in range(img.width)
        if px[x, y][3] > 0 and min(px[x, y][0], px[x, y][2]) - px[x, y][1] >= 26
    )


def test_rekey_cleans_fringe_once_and_writes_marker(tmp_path):
    _write_pair(tmp_path, "Door_1", _fringed_high())
    _write_pair(tmp_path, "Gem_2", _purple_high())
    purple_before = (tmp_path / "Gem_2_highres.png").read_bytes()
    (tmp_path / "Broken_3.png").write_bytes(b"not a png")

    counts = rekey.run_magenta_rekey_once(tmp_path, pause=0)
    assert counts == {"processed": 4, "changed": 2, "bad": 1}
    assert (tmp_path / rekey.MARKER_NAME).exists()

    # Same file names, no leftovers, bad file untouched.
    names = sorted(p.name for p in tmp_path.iterdir() if not p.name.startswith("persistent_worlds.db"))
    assert names == sorted(
        ["Door_1.png", "Door_1_highres.png", "Gem_2.png", "Gem_2_highres.png", "Broken_3.png", rekey.MARKER_NAME]
    )
    assert (tmp_path / "Broken_3.png").read_bytes() == b"not a png"

    high = Image.open(tmp_path / "Door_1_highres.png").convert("RGBA")
    assert _rim_spill(high) < 50
    assert high.getpixel((128, 128)) == (130, 130, 130, 255)
    # The 64px file is the nearest-neighbour derivative of the cleaned 256px file.
    low = Image.open(tmp_path / "Door_1.png").convert("RGBA")
    assert low.tobytes() == SpriteManager._force_resize(high.copy(), 64).tobytes()
    # Purple content is left byte-identical (the global hard key is not applied again).
    assert (tmp_path / "Gem_2_highres.png").read_bytes() == purple_before


def test_rekey_skips_when_marker_exists(tmp_path):
    _write_pair(tmp_path, "Door_1", _fringed_high())
    before = (tmp_path / "Door_1_highres.png").read_bytes()
    (tmp_path / rekey.MARKER_NAME).write_text("done\n", encoding="utf-8")

    assert rekey.run_magenta_rekey_once(tmp_path, pause=0) is None
    assert (tmp_path / "Door_1_highres.png").read_bytes() == before
    assert rekey.start_magenta_rekey_in_background(tmp_path) is None


def test_rekey_is_idempotent_across_runs(tmp_path):
    _write_pair(tmp_path, "Door_1", _fringed_high())
    assert rekey.run_magenta_rekey_once(tmp_path, pause=0)["changed"] == 2
    after_first = (tmp_path / "Door_1_highres.png").read_bytes()
    assert rekey.run_magenta_rekey_once(tmp_path, pause=0) is None
    assert (tmp_path / "Door_1_highres.png").read_bytes() == after_first


def test_rekey_background_start_respects_opt_out_and_runs(tmp_path, monkeypatch, capsys):
    _write_pair(tmp_path, "Door_1", _fringed_high())
    monkeypatch.setenv("SPRITE_REKEY_ON_STARTUP", "0")
    assert rekey.start_magenta_rekey_in_background(tmp_path) is None
    assert not (tmp_path / rekey.MARKER_NAME).exists()

    monkeypatch.setenv("SPRITE_REKEY_ON_STARTUP", "1")
    thread = rekey.start_magenta_rekey_in_background(tmp_path)
    assert thread is not None and thread.daemon
    thread.join(timeout=60)
    assert (tmp_path / rekey.MARKER_NAME).exists()
    assert "magenta re-key v1: processed=2 changed=2 bad=0" in capsys.readouterr().out