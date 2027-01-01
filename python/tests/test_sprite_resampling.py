import pytest
from PIL import Image, ImageDraw

from core.sprites.sprite_manager import SpriteManager


def pixels(img):
    return [img.getpixel((x, y)) for y in range(img.height) for x in range(img.width)]


@pytest.mark.parametrize("operation", ["force", "crop", "full"])
def test_smooth_resize_ignores_hidden_colors_at_transparent_edges(operation):
    color = (210, 180, 140, 255)
    box = (1, 1, 254, 254) if operation == "full" else (33, 33, 222, 222)

    def render(hidden):
        img = Image.new("RGBA", (256, 256), hidden)
        ImageDraw.Draw(img).ellipse(box, fill=color)
        if operation == "force":
            return SpriteManager._force_resize(img, 64)
        return SpriteManager._crop_to_fill(img, operation == "full", target=64)

    reference = render((210, 180, 140, 0))
    for hidden in [(0, 0, 0, 0), (255, 0, 255, 0)]:
        out = render(hidden)
        assert out.mode == "RGBA"
        assert out.size == (64, 64)
        assert out.tobytes() == reference.tobytes()

    px = pixels(reference)
    assert any(16 <= p[3] < 240 for p in px), "edges should be antialiased"
    # Lanczos may overshoot slightly near edges, but fully visible translucent
    # pixels must not become dark or magenta.
    for r, g, b, a in px:
        if a >= 64:
            assert r >= g >= b
            assert r >= 195 and g >= 165 and b >= 125


def test_crop_preserves_partially_transparent_pixels():
    img = Image.new("RGBA", (32, 32), (0, 0, 0, 0))
    color = (200, 160, 120, 128)
    ImageDraw.Draw(img).rectangle((8, 8, 23, 23), fill=color)
    out = SpriteManager._crop_to_fill(img, False)
    center = out.getpixel((16, 16))
    assert all(abs(center[i] - color[i]) <= 2 for i in range(4))


def test_small_sprite_is_upscaled_smoothly_after_removing_magenta():
    img = Image.new("RGBA", (16, 16), (255, 0, 255, 255))
    ImageDraw.Draw(img).ellipse((4, 4, 11, 11), fill=(210, 180, 140, 255))
    processed = SpriteManager._process_image(img)
    out = SpriteManager._force_resize(processed, 64)
    px = pixels(out)
    assert any(16 <= p[3] < 240 for p in px)
    for r, g, b, a in px:
        if a >= 64:
            assert r >= g >= b
            assert r >= 195 and g >= 165 and b >= 125
