"""
Tests for SpriteManager (real Grok Imagine path only — no mock mode).

These tests monkeypatch the Imagine call so they do not require real credentials.
"""

import asyncio
import json
import time

import httpx
import pytest
from PIL import Image, ImageDraw
from io import BytesIO

from core.sprites.sprite_manager import SpriteManager, get_sprite_manager
from core.headless import paths as paths_module


@pytest.fixture(autouse=True)
def _no_runware_unless_a_test_sets_it(monkeypatch):
    monkeypatch.delenv("RUNWARE_API_KEY", raising=False)
    monkeypatch.delenv("RUNWARE_MODEL", raising=False)


@pytest.mark.asyncio
async def test_runware_key_calls_klein_9b_at_512_with_filter_off(tmp_path, monkeypatch):
    monkeypatch.setenv("RUNWARE_API_KEY", "rw-test-key")
    monkeypatch.setenv("FAL_API_KEY", "fal-test-key")  # Runware wins over fal
    monkeypatch.delenv("IMG_API_KEY", raising=False)
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)

    m = SpriteManager()
    assert m._active_image_backend() == ("runware:400@2", "https://api.runware.ai/v1")
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import base64
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["task"] = json.loads(request.content.decode())[0]
        img = Image.new("RGB", (512, 512), (255, 0, 255))
        from PIL import ImageDraw
        ImageDraw.Draw(img).rectangle([40, 40, 472, 472], fill=(40, 90, 160))
        buf = BytesIO()
        img.save(buf, format="PNG")
        return httpx.Response(200, json={"data": [{"imageBase64Data": base64.b64encode(buf.getvalue()).decode(), "cost": 0.001}]})

    m._http = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)
    data = await m.get_bytes("RunwareSlime", "a blue slime", 64)
    assert data is not None
    assert seen["url"] == "https://api.runware.ai/v1"
    assert seen["auth"] == "Bearer rw-test-key"
    t = seen["task"]
    assert t["model"] == "runware:400@2" and t["steps"] == 4
    assert (t["width"], t["height"]) == (512, 512)
    assert t["safety"] == {"checkContent": False}
    assert "a blue slime" in t["positivePrompt"]


def test_missing_key_raises_clear_error(monkeypatch):
    monkeypatch.delenv("IMG_API_KEY", raising=False)
    monkeypatch.delenv("IMG_API_KEY", raising=False)  # legacy name
    monkeypatch.delenv("IMG_API_URL", raising=False)
    monkeypatch.delenv("IMG_URL", raising=False)
    monkeypatch.delenv("FAL_API_KEY", raising=False)

    with pytest.raises(ValueError, match="IMG_API_KEY.*required"):
        SpriteManager()


def test_normalize_and_cache_key_stable(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    m = SpriteManager()
    k1 = m._get_cache_key("PlayerBody", "armored adventurer with flowing red cape")
    k2 = m._get_cache_key("PlayerBody", "Armored Adventurer with flowing red cape.")
    assert k1 == k2
    assert "PlayerBody_" in k1


@pytest.mark.asyncio
async def test_fal_key_calls_flux2_at_512(tmp_path, monkeypatch):
    monkeypatch.setenv("FAL_API_KEY", "fal-test-key")
    monkeypatch.delenv("IMG_API_KEY", raising=False)
    monkeypatch.delenv("IMG_API_URL", raising=False)
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)

    m = SpriteManager()
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        import base64
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content.decode())
        img = Image.new("RGB", (256, 256), (255, 0, 255))
        from PIL import ImageDraw
        ImageDraw.Draw(img).rectangle([20, 20, 236, 236], fill=(40, 90, 160))
        buf = BytesIO()
        img.save(buf, format="PNG")
        data_uri = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")
        return httpx.Response(200, json={"images": [{"url": data_uri}]})

    m._http = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)
    data = await m.get_bytes("FluxSlime", "a blue slime", 64)
    assert data is not None
    assert seen["url"] == "https://fal.run/fal-ai/flux-2"
    assert seen["auth"] == "Key fal-test-key"
    assert seen["body"]["image_size"] == {"width": 512, "height": 512}
    assert seen["body"]["guidance_scale"] == 2.5
    assert seen["body"]["output_format"] == "png"
    assert seen["body"]["num_inference_steps"] == 28


def test_startup_message_reports_flux_when_fal_key_set(monkeypatch, capsys):
    monkeypatch.setenv("FAL_API_KEY", "fal-test-key")
    monkeypatch.delenv("IMG_API_KEY", raising=False)
    monkeypatch.setenv("IMG_API_URL", "https://api.x.ai/v1/images/generations")

    SpriteManager()
    out = capsys.readouterr().out
    assert "[SpriteManager] fal-ai/flux-2 enabled" in out
    assert "URL: https://fal.run/fal-ai/flux-2" in out
    assert "Grok Imagine" not in out
    assert "api.x.ai" not in out


def test_startup_message_reports_grok_model(monkeypatch, capsys):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setenv("IMG_API_URL", "https://api.x.ai/v1/images/generations")
    monkeypatch.delenv("FAL_API_KEY", raising=False)

    SpriteManager()
    out = capsys.readouterr().out
    assert "[SpriteManager] grok-imagine-image-2.0 enabled" in out
    assert "URL: https://api.x.ai/v1/images/generations" in out
    assert "fal-ai/flux-2" not in out
    assert "Grok Imagine" not in out


@pytest.mark.asyncio
async def test_generation_uses_real_path_and_produces_pngs(tmp_path, monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)

    m = SpriteManager()

    # Monkeypatch the actual network call to return a fake valid image
    async def fake_imagine(desc, fill_cell=False):
        img = Image.new("RGB", (256, 256), (255, 0, 255))
        # Draw something non-magenta so after processing we have visible content
        from PIL import ImageDraw
        draw = ImageDraw.Draw(img)
        draw.rectangle([20, 20, 236, 236], fill=(80, 120, 180))
        return img.convert("RGBA")

    m._call_imagine = fake_imagine   # type: ignore

    data = await m.get_bytes("TestChest", "wooden treasure chest with iron bands", size=64)
    assert data is not None
    assert data[:4] == b"\x89PNG"

    high = await m.get_bytes("TestChest", "wooden treasure chest with iron bands", size=256)
    assert high is not None
    assert high[:4] == b"\x89PNG"

    # Disk cache hit on second call
    data2 = await m.get_bytes("TestChest", "wooden treasure chest with iron bands", size=64)
    assert data2 == data


@pytest.mark.asyncio
async def test_empty_description_returns_none(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    m = SpriteManager()
    assert await m.get_bytes("Inventory", "") is None
    assert await m.get_bytes("Inventory", "   ") is None


@pytest.mark.asyncio
async def test_different_descriptions_get_different_files(tmp_path, monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)

    m = SpriteManager()

    async def fake_imagine(desc, fill_cell=False):
        img = Image.new("RGB", (256, 256), (255, 0, 255))
        from PIL import ImageDraw
        draw = ImageDraw.Draw(img)
        draw.rectangle([20, 20, 236, 236], fill=(100, 80, 60))
        return img.convert("RGBA")

    m._call_imagine = fake_imagine   # type: ignore

    await m.get_bytes("Fountain", "beautiful fountain spouting water", 64)
    await m.get_bytes("Fountain", "beautiful fountain spouting blood", 64)

    files = list(tmp_path.glob("Fountain_*.png"))
    assert len({f.name for f in files}) >= 2


def test_get_sprite_manager_singleton(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    m1 = get_sprite_manager()
    m2 = get_sprite_manager()
    assert m1 is m2


# ------------------------------------------------------------------
# Final-phase resilience, rate limiting, and cache hygiene tests
# (All use monkeypatching; no real API keys or network required)
# ------------------------------------------------------------------

@pytest.mark.asyncio
async def test_sprite_retries_on_transient_then_succeeds(tmp_path, monkeypatch):
    """Transient 5xx at HTTP layer should be retried inside _call_imagine and succeed."""
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    # Without a URL the post fails as a non-retryable error before reaching the transport.
    monkeypatch.setenv("IMG_API_URL", "https://imagine.test/v1/images/generations")
    monkeypatch.delenv("FAL_API_KEY", raising=False)
    monkeypatch.setenv("IMG_MAX_RETRIES", "3")
    monkeypatch.setenv("IMG_RETRY_BASE", "0.01")
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)

    m = SpriteManager()

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 2:
            return httpx.Response(503, json={"error": "temp"})
        # success: minimal valid b64 image response shape (the code expects b64_json with data[0])
        # We short-circuit by making _call return early via transport? Instead, let real path run
        # but to keep simple, return a shape that will cause decode success after processing.
        # Easier: pre-create the client with transport, and let the resilience call it.
        # For the success response we still need the imagine shape.
        # Return 200 with a tiny valid b64 (the code will decode to PIL).
        import base64
        from io import BytesIO
        from PIL import Image as PILImage, ImageDraw as PILDraw
        img = PILImage.new("RGB", (64, 64), (255, 0, 255))
        d = PILDraw.Draw(img)
        d.rectangle([5, 5, 59, 59], fill=(80, 120, 90))
        buf = BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return httpx.Response(200, json={"data": [{"b64_json": b64}]})

    transport = httpx.MockTransport(handler)
    # Pre-create the http client with our failing-then-ok transport so the retry loop inside _call_imagine sees it
    m._http = httpx.AsyncClient(transport=transport, timeout=5.0)

    data = await m.get_bytes("RetryChest", "a wooden chest that retries", 64)
    assert data is not None
    assert calls["n"] >= 2  # at least the failure + success went through transport


@pytest.mark.asyncio
async def test_sprite_fallback_after_all_retries(tmp_path, monkeypatch):
    """All retries exhausted at HTTP layer -> _generate produces fallback tile (data not None)."""
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    # Without a URL the post fails as a non-retryable error before reaching the transport.
    monkeypatch.setenv("IMG_API_URL", "https://imagine.test/v1/images/generations")
    monkeypatch.delenv("FAL_API_KEY", raising=False)
    monkeypatch.setenv("IMG_MAX_RETRIES", "2")
    monkeypatch.setenv("IMG_RETRY_BASE", "0.0")
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)

    m = SpriteManager()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "permanent"})

    transport = httpx.MockTransport(handler)
    m._http = httpx.AsyncClient(transport=transport, timeout=5.0)

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, json={"error": "permanent"})

    m._http = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)

    data = await m.get_bytes("FailObj", "this will fallback", 64)
    assert calls["n"] == 2  # both attempts reached the image service
    assert data is not None  # fallback tile still produced even after retries
    assert data[:4] == b"\x89PNG"


@pytest.mark.asyncio
async def test_rate_limiter_basic_spacing(monkeypatch):
    # Spy on sleep; force the limiter to decide to wait on second acquire
    sleeps: list[float] = []

    async def fake_sleep(d):
        sleeps.append(d)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    from core.sprites.sprite_manager import _RateLimiter
    rl = _RateLimiter(min_interval=0.05)

    # First acquire records last
    await rl.acquire()
    # Force "time travel" so the next acquire sees positive wait (simulates real passage of < interval)
    rl._last = time.monotonic() - 0.01  # pretend last was recent

    await rl.acquire()

    assert len(sleeps) >= 1
    assert any(s >= 0.03 for s in sleeps)


@pytest.mark.asyncio
async def test_cache_hygiene_sweeps_orphans_and_tmps(tmp_path, monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)

    # Pre-populate mess: a lone low, a lone high, and a .tmp
    (tmp_path / "OrphanLow_123.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    (tmp_path / "OrphanHigh_456_highres.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
    (tmp_path / "Stale_999.tmp.png").write_bytes(b"partial")

    SpriteManager()  # triggers sweep in __init__

    # Orphans and tmps should be gone
    assert not (tmp_path / "OrphanLow_123.png").exists()
    assert not (tmp_path / "OrphanHigh_456_highres.png").exists()
    assert not any(tmp_path.glob("*.tmp*"))


@pytest.mark.asyncio
async def test_get_bytes_unlinks_corrupt_png_and_regens(tmp_path, monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)

    m = SpriteManager()

    # Write a corrupt (too small / bad header) file for the expected key
    key = m._get_cache_key("CorruptObj", "a broken sprite on disk")
    low, _ = m._paths_for_key(key)
    low.write_bytes(b"NOTAPNG")

    generated = {"did": False}

    async def fake_gen(desc, fill_cell=False):
        generated["did"] = True
        img = Image.new("RGB", (256, 256), (255, 0, 255))
        from PIL import ImageDraw
        draw = ImageDraw.Draw(img)
        draw.rectangle([10, 10, 246, 246], fill=(60, 60, 180))
        return img.convert("RGBA")

    m._call_imagine = fake_gen  # type: ignore

    data = await m.get_bytes("CorruptObj", "a broken sprite on disk", 64)
    assert data is not None
    assert generated["did"] is True
    # The corrupt file was replaced by a real one
    assert m._is_valid_png(low)


def test_is_valid_png_and_files_exist_helpers(monkeypatch, tmp_path):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)

    m = SpriteManager()
    good = tmp_path / "good.png"
    good.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 200)
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"short")

    assert m._is_valid_png(good) is True
    assert m._is_valid_png(bad) is False
    assert m._is_valid_png(tmp_path / "nope.png") is False


def _solid_sprite():
    img = Image.new("RGB", (256, 256), (255, 0, 255))
    from PIL import ImageDraw
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 236, 236], fill=(80, 120, 180))
    return img.convert("RGBA")


def _manager(tmp_path, monkeypatch) -> SpriteManager:
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)
    return SpriteManager()


class _ScriptJudge:
    def __init__(self, scores_for):
        self.calls: list[dict[str, str]] = []
        self._scores_for = scores_for

    async def same_appearance(self, description: str, candidates: dict[str, str]) -> dict[str, float]:
        self.calls.append(dict(candidates))
        return self._scores_for(description, candidates)


@pytest.mark.asyncio
async def test_same_wording_reuses_file_and_rewrites_description(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)
    calls = {"n": 0}

    async def fake_imagine(desc, fill_cell=False):
        calls["n"] += 1
        return _solid_sprite()

    m._call_imagine = fake_imagine  # type: ignore
    first = await m.get_bytes("WaterSlime", "bluish slime monster", 64)
    objects = {"WaterSlime_1": {"sprite_description": "Bluish slime monster."}}
    await m.adopt_cached_descriptions(objects)

    assert objects["WaterSlime_1"]["sprite_description"] == "bluish slime monster"
    second = await m.get_bytes("WaterSlime_1", objects["WaterSlime_1"]["sprite_description"], 64)
    assert second == first
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_jev_runs_before_imagine_and_reuses_on_a_clear_match(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)
    order: list[str] = []

    async def fake_imagine(desc, fill_cell=False):
        order.append("imagine:" + desc)
        return _solid_sprite()

    def scores(description, candidates):
        return {
            key: 0.97 if "bluish" in cached and "blue" in description else 0.05
            for key, cached in candidates.items()
        }

    judge = _ScriptJudge(scores)
    m._judge = judge  # type: ignore
    m._call_imagine = fake_imagine  # type: ignore

    original = await m.get_bytes("WaterSlime", "bluish slime monster", 64)
    objects = {"WaterSlime_1": {"sprite_description": "a small blue slime creature"}}
    await m.adopt_cached_descriptions(objects)

    assert objects["WaterSlime_1"]["sprite_description"] == "bluish slime monster"
    reused = await m.get_bytes("WaterSlime_1", "bluish slime monster", 64)
    assert reused == original
    assert order == ["imagine:bluish slime monster"]
    assert judge.calls
    assert "bluish slime monster" in judge.calls[0].values()


@pytest.mark.asyncio
async def test_close_scores_still_generate(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)
    calls: list[str] = []

    async def fake_imagine(desc, fill_cell=False):
        calls.append(desc)
        return _solid_sprite()

    async def scores(description, candidates):
        # Both cached slimes look plausible. The margin rule must refuse.
        return {key: 0.90 if i == 0 else 0.80 for i, key in enumerate(candidates)}

    m._call_imagine = fake_imagine  # type: ignore
    await m.get_bytes("WaterSlime", "bluish slime monster", 64)
    await m.get_bytes("BloodSlime", "crimson blood slime", 64)
    m._judge = _ScriptJudge(lambda d, c: {})  # type: ignore
    m._judge.same_appearance = scores  # type: ignore

    await m.get_bytes("Slime3", "a glistening slime", 64)
    assert calls == ["bluish slime monster", "crimson blood slime", "a glistening slime"]


@pytest.mark.asyncio
async def test_fallback_is_not_a_match_candidate_and_is_retried(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)
    calls: list[str] = []

    async def fake_imagine(desc, fill_cell=False):
        calls.append(desc)
        if calls.count("this will fallback") == 1:
            return None
        return _solid_sprite()

    m._call_imagine = fake_imagine  # type: ignore
    await m.get_bytes("WaterSlime", "bluish slime monster", 64)
    placeholder = await m.get_bytes("FailObj", "this will fallback", 64)
    assert placeholder is not None

    seen: list[dict[str, str]] = []

    async def scores(description, candidates):
        seen.append(dict(candidates))
        return {key: 0.1 for key in candidates}

    m._judge = _ScriptJudge(lambda d, c: {})  # type: ignore
    m._judge.same_appearance = scores  # type: ignore

    await m.get_bytes("Chest", "wooden chest", 64)
    assert seen
    assert all("this will fallback" not in cand.values() for cand in seen)
    assert "bluish slime monster" in seen[0].values()

    again = await m.get_bytes("FailObj", "this will fallback", 64)
    assert again is not None
    assert calls.count("this will fallback") == 2


@pytest.mark.asyncio
async def test_judge_error_still_generates(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)
    calls: list[str] = []

    async def fake_imagine(desc, fill_cell=False):
        calls.append(desc)
        return _solid_sprite()

    async def boom(description, candidates):
        raise RuntimeError("jev down")

    m._call_imagine = fake_imagine  # type: ignore
    await m.get_bytes("WaterSlime", "bluish slime monster", 64)
    m._judge = _ScriptJudge(lambda d, c: {})  # type: ignore
    m._judge.same_appearance = boom  # type: ignore

    data = await m.get_bytes("Chest", "wooden chest", 64)
    assert data is not None
    assert calls == ["bluish slime monster", "wooden chest"]


@pytest.mark.asyncio
async def test_parallel_paraphrases_imagine_once(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)
    calls: list[str] = []

    async def fake_imagine(desc, fill_cell=False):
        calls.append(desc)
        await asyncio.sleep(0.05)
        return _solid_sprite()

    async def scores(description, candidates):
        return {
            key: 0.99 if "bluish" in cached else 0.0
            for key, cached in candidates.items()
        }

    m._judge = _ScriptJudge(lambda d, c: {})  # type: ignore
    m._judge.same_appearance = scores  # type: ignore
    m._call_imagine = fake_imagine  # type: ignore

    first, second = await asyncio.gather(
        m.get_bytes("WaterSlime", "bluish slime monster", 64),
        m.get_bytes("WaterSlime_1", "a small blue slime creature", 64),
    )
    assert first == second
    assert calls == ["bluish slime monster"]


def test_fallback_question_mark_is_colorful_and_transparent():
    from core.sprites.sprite_manager import _colorful_question_mark

    img = _colorful_question_mark(256)
    assert img.mode == "RGBA"
    assert img.size == (256, 256)
    # Corners must be fully transparent — no solid plate behind the mark.
    assert img.getpixel((0, 0))[3] == 0
    assert img.getpixel((255, 255))[3] == 0
    assert img.getpixel((0, 255))[3] == 0
    assert img.getpixel((255, 0))[3] == 0
    opaque = [
        img.getpixel((x, y))
        for y in range(256)
        for x in range(256)
        if img.getpixel((x, y))[3] > 200
    ]
    assert len(opaque) > 200
    hues = {(r // 16, g // 16, b // 16) for r, g, b, _a in opaque}
    assert len(hues) >= 6


@pytest.mark.asyncio
async def test_422_is_not_retried_until_description_changes(tmp_path, monkeypatch):
    """A provider guardrail (HTTP 422) must not retrigger Imagine until the description changes."""
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.setenv("IMG_API_URL", "https://example.test/imagine")
    monkeypatch.delenv("FAL_API_KEY", raising=False)
    monkeypatch.setenv("IMG_MAX_RETRIES", "2")
    monkeypatch.setenv("IMG_RETRY_BASE", "0.0")
    monkeypatch.setattr(paths_module, "SPRITE_CACHE_DIR", tmp_path)
    import core.sprites.sprite_manager as sm_mod
    monkeypatch.setattr(sm_mod, "SPRITE_CACHE_DIR", tmp_path)

    calls = {"n": 0}

    def _ok_image() -> httpx.Response:
        img = Image.new("RGB", (256, 256), (255, 0, 255))
        from PIL import ImageDraw
        ImageDraw.Draw(img).rectangle([20, 20, 236, 236], fill=(80, 120, 180))
        buf = BytesIO()
        img.save(buf, format="PNG")
        import base64
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return httpx.Response(200, json={"data": [{"b64_json": b64}]})

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        prompt = str(body.get("prompt") or "")
        if "forbidden appearance" in prompt:
            return httpx.Response(422, json={"error": "Unprocessable Entity"})
        return _ok_image()

    def manager() -> SpriteManager:
        m = SpriteManager()
        m._http = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=5.0)
        return m

    m = manager()
    first = await m.get_bytes("PlayerBody", "a forbidden appearance", 64)
    second = await m.get_bytes("PlayerBody", "a forbidden appearance", 64)
    assert first is not None and first[:4] == b"\x89PNG"
    assert second == first
    assert calls["n"] == 1  # same wording, same object: no second provider call

    # A new manager (process restart) must still honor the remembered rejection.
    m2 = manager()
    again = await m2.get_bytes("PlayerBody", "a forbidden appearance", 64)
    assert again == first
    assert calls["n"] == 1

    # The same blocked wording on a different object must not call the provider either.
    other = await m2.get_bytes("Goblin", "a forbidden appearance", 64)
    assert other is not None
    assert calls["n"] == 1

    # Rejected wording is remembered and is not offered to Jev as a match candidate.
    assert m2._catalog.is_rejected("a forbidden appearance")
    cands = m2._catalog.candidates(m2._real_files)
    assert all("a forbidden appearance" not in v for v in cands.values())

    # Only a changed description may try the provider again.
    before = calls["n"]
    changed = await m2.get_bytes("PlayerBody", "a brand new appearance", 64)
    assert changed is not None
    assert changed != first
    assert calls["n"] == before + 1

    # The served fallback is a colorful '?' with a transparent background.
    img = Image.open(BytesIO(first)).convert("RGBA")
    assert img.size == (64, 64)
    assert img.getpixel((0, 0))[3] == 0
    assert img.getpixel((63, 63))[3] == 0
    opaque = [
        img.getpixel((x, y))
        for y in range(64)
        for x in range(64)
        if img.getpixel((x, y))[3] > 200
    ]
    assert len(opaque) > 20
    hues = {(r // 16, g // 16, b // 16) for r, g, b, _a in opaque}
    assert len(hues) >= 4



def test_startup_message_reports_appearance_matching(monkeypatch, capsys):
    monkeypatch.setenv("IMG_API_KEY", "fake-key-for-test")
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    SpriteManager()
    assert "[SpriteManager] appearance matching: off (TYPESAFE_API_KEY missing)" in capsys.readouterr().out
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-test")
    SpriteManager()
    assert "[SpriteManager] appearance matching: on | min=0.85 margin=0.15" in capsys.readouterr().out


def _pick_files(tmp_path, color):
    low, high = tmp_path / "pick.png", tmp_path / "pick_highres.png"
    Image.new("RGBA", (64, 64), color).save(low)
    Image.new("RGBA", (256, 256), color).save(high)
    return low, high


@pytest.mark.asyncio
async def test_registered_pick_is_reused_by_other_objects(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)
    calls = {"n": 0}

    async def fake_imagine(desc, fill_cell=False):
        calls["n"] += 1
        return _solid_sprite()

    m._call_imagine = fake_imagine  # type: ignore
    low, high = _pick_files(tmp_path, (10, 200, 30, 255))
    assert await m.register_sprite("Hero", "knight without helmet", low, high)
    # Same wording on another object: exact reuse, no new image.
    assert await m.get_bytes("Guard", "Knight without helmet.", 64) == low.read_bytes()

    # A similar wording reaches it through appearance matching.
    m._judge = _ScriptJudge(lambda d, c: {k: 0.95 if "knight" in v else 0.0 for k, v in c.items()})  # type: ignore
    assert await m.get_bytes("Captain", "a knight with no helmet", 256) == high.read_bytes()
    assert calls["n"] == 0


@pytest.mark.asyncio
async def test_register_keeps_an_existing_sprite_for_that_wording(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)

    async def fake_imagine(desc, fill_cell=False):
        return _solid_sprite()

    m._call_imagine = fake_imagine  # type: ignore
    before = await m.get_bytes("Hero", "knight without helmet", 64)
    low, high = _pick_files(tmp_path, (200, 10, 30, 255))
    assert not await m.register_sprite("Hero", "knight without helmet", low, high)
    assert await m.get_bytes("Hero", "knight without helmet", 64) == before


@pytest.mark.asyncio
async def test_prompt_asks_for_an_isolated_sprite_with_a_terrain_exception(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv("IMG_API_URL", "https://imagine.test/v1/images/generations")
    m.img_api_url = "https://imagine.test/v1/images/generations"
    seen = {}

    async def fake_post(prompt):
        seen["prompt"] = prompt
        return _solid_sprite()

    m._post_grok = fake_post  # type: ignore
    await m._call_imagine("a wooden chest")
    prompt = seen["prompt"]
    assert prompt.startswith("Generate a single isolated game sprite of the concept")
    assert "vibrant colors" not in prompt and "muted" not in prompt
    assert "dungeon tile" not in prompt and "roguelike aesthetic" not in prompt and "rich detail" not in prompt
    assert "No floor, no ground, no tile" not in prompt
    assert "three-quarter top-down view" in prompt
    assert "If the concept is terrain" in prompt and "straight-overhead square texture" in prompt
    assert prompt.endswith('Core concept is: "a wooden chest"')
    from core.sprites.sprite_manager import bind_sprite_style, reset_sprite_style

    plain_key = m._get_cache_key("Chest", "a wooden chest")
    token = bind_sprite_style("muted stone-and-iron palette, flat tones, even lighting")
    try:
        assert m._get_cache_key("Chest", "a wooden chest") == plain_key
        await m._call_imagine("a wooden chest")
    finally:
        reset_sprite_style(token)
    styled = seen["prompt"]
    assert styled.endswith("Scene style: muted stone-and-iron palette, flat tones, even lighting.")
    assert 'Core concept is: "a wooden chest"' in styled
    assert m._get_cache_key("Chest", "a wooden chest") == plain_key


@pytest.mark.asyncio
async def test_fill_cell_uses_seamless_prompt_and_distinct_cache_key(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)
    monkeypatch.setenv("IMG_API_URL", "https://imagine.test/v1/images/generations")
    m.img_api_url = "https://imagine.test/v1/images/generations"
    seen = {}

    async def fake_post(prompt):
        seen["prompt"] = prompt
        return Image.new("RGBA", (64, 64), (40, 120, 50, 255))

    m._post_grok = fake_post  # type: ignore
    await m._call_imagine("short green town grass", fill_cell=True)
    prompt = seen["prompt"]
    lowered = prompt.lower()
    assert "isolated sprite" not in lowered
    assert "with no centered object or patch" in lowered
    assert "three-quarter" not in lowered
    assert "#ff00ff" not in lowered
    assert "magenta" not in lowered
    assert "seamless top-down 2d game background texture tile" in lowered
    assert "from edge to edge" in lowered
    assert "show only the single described material in its true color" in lowered
    assert "uniform, even, shadowless lighting across the entire frame" in lowered
    assert "full-bleed" not in lowered
    assert "tile seamlessly" not in lowered
    assert prompt.endswith('Core concept is: "short green town grass"')

    plain = m._get_cache_key("Grass", "short green town grass")
    filled = m._get_cache_key("Grass", "short green town grass", fill_cell=True)
    assert filled == f"{plain}_fill"
    assert m._get_cache_key("Grass", "short green town grass", fill_cell=False) == plain


def test_fill_cell_process_skips_chroma_key_and_keeps_full_bleed():
    img = Image.new("RGBA", (32, 32), (40, 140, 50, 255))
    img.putpixel((0, 0), (255, 0, 255, 255))
    out = SpriteManager._process_image(img, fill_cell=True)
    assert out.size == (32, 32)
    assert out.getpixel((0, 0)) == (255, 0, 255, 255)
    assert out.getpixel((16, 16)) == (40, 140, 50, 255)
    assert all(out.getpixel((x, y))[3] == 255 for y in range(32) for x in range(32))


@pytest.mark.asyncio
async def test_fill_cell_generation_resizes_without_transparent_border(tmp_path, monkeypatch):
    m = _manager(tmp_path, monkeypatch)

    async def fake_imagine(desc, fill_cell=False):
        assert fill_cell is True
        img = Image.new("RGBA", (48, 48), (30, 110, 40, 255))
        img.putpixel((0, 0), (20, 80, 30, 255))
        return img

    m._call_imagine = fake_imagine  # type: ignore
    data = await m.get_bytes("Grass", "short green town grass", 64, fill_cell=True)
    assert data is not None
    tile = Image.open(BytesIO(data)).convert("RGBA")
    assert tile.size == (64, 64)
    assert all(tile.getpixel((x, y))[3] == 255 for y in range(64) for x in range(64))
    key = m._get_cache_key("Grass", "short green town grass", fill_cell=True)
    assert key.endswith("_fill")
    assert (tmp_path / f"{key}.png").exists()
    # The old isolated-sprite cache key is left unused.
    assert not (tmp_path / f"{m._get_cache_key('Grass', 'short green town grass')}.png").exists()


def _count_edge_spill(img: Image.Image, min_spill: int = 26) -> int:
    """Opaque pixels adjacent to transparency with min(R, B) - G >= min_spill."""
    pixels = img.load()
    width, height = img.size
    count = 0
    for y in range(height):
        for x in range(width):
            r, g, b, a = pixels[x, y]
            if a == 0 or min(r, b) - g < min_spill:
                continue
            edge = False
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
                nx, ny = x + dx, y + dy
                if 0 <= nx < width and 0 <= ny < height and pixels[nx, ny][3] == 0:
                    edge = True
                    break
            if edge:
                count += 1
    return count


def test_process_image_keys_near_magenta():
    img = Image.new("RGBA", (32, 32), (255, 0, 255, 255))
    img.putpixel((8, 8), (250, 10, 250, 255))
    img.putpixel((16, 16), (40, 180, 50, 255))
    out = SpriteManager._process_image(img)
    assert out.size == (32, 32)
    assert out.getpixel((0, 0))[3] == 0
    assert out.getpixel((31, 31))[3] == 0
    # The remaining green pixel is cropped and scaled to fill the cell (with padding).
    assert out.getpixel((16, 16))[:3] == (40, 180, 50)
    # Near-magenta must not survive as an opaque pixel.
    for y in range(32):
        for x in range(32):
            r, g, b, a = out.getpixel((x, y))
            if a > 0:
                assert not (r > 200 and b > 200 and g < 30)


def test_process_image_despills_antialiased_fringe():
    img = Image.new("RGBA", (64, 64), (255, 0, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.ellipse([12, 12, 51, 51], fill=(130, 130, 130, 255))
    pixels = img.load()
    fringe = []
    for y in range(64):
        for x in range(64):
            r, g, b, _a = pixels[x, y]
            if (r, g, b) == (255, 0, 255):
                continue
            for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1), (-1, -1), (1, 1), (-1, 1), (1, -1)):
                nx, ny = x + dx, y + dy
                if 0 <= nx < 64 and 0 <= ny < 64 and pixels[nx, ny][:3] == (255, 0, 255):
                    fringe.append((x, y))
                    break
    # 18% magenta mixed into the gray silhouette; just outside the 0.70 hard key.
    t = 0.18
    for x, y in fringe:
        r, g, b, _a = pixels[x, y]
        pixels[x, y] = (
            int(r * (1 - t) + 255 * t),
            int(g * (1 - t)),
            int(b * (1 - t) + 255 * t),
            255,
        )
    # Stage 1 already keys exact #FF00FF; count the leftover halo against that.
    for y in range(64):
        for x in range(64):
            r, g, b, a = pixels[x, y]
            if (r, g, b) == (255, 0, 255):
                pixels[x, y] = (r, g, b, 0)
    before = _count_edge_spill(img)
    assert before > 80
    out = SpriteManager._process_image(img)
    assert out.getpixel((32, 32)) == (130, 130, 130, 255)
    assert out.getpixel((0, 0))[3] == 0
    # Crop-to-fill can enlarge leftover fringe, so the old 40-pixel cap no longer holds.
    # The halo must still shrink, and the interior of the disc must stay clean gray.
    assert _count_edge_spill(out) < before
    # A box well inside the disc; the bounding box itself is square around a circle.
    for y in range(24, 41):
        for x in range(24, 41):
            assert out.getpixel((x, y)) == (130, 130, 130, 255)


def test_process_image_preserves_purple_and_pink_content():
    purple = Image.new("RGBA", (64, 64), (255, 0, 255, 255))
    ImageDraw.Draw(purple).ellipse([10, 10, 53, 53], fill=(100, 50, 160, 255))
    out_purple = SpriteManager._process_image(purple)
    assert out_purple.getpixel((32, 32)) == (100, 50, 160, 255)
    opaque = [
        out_purple.getpixel((x, y))
        for y in range(64)
        for x in range(64)
        if out_purple.getpixel((x, y))[3] > 0
    ]
    assert len(opaque) > 1400
    assert out_purple.getpixel((32, 32)) == (100, 50, 160, 255)
    # Smooth edges keep the purple hue; ignore nearly transparent pixels, where
    # converting back from premultiplied alpha magnifies rounding.
    for r, g, b, a in opaque:
        assert a > 0
        if a >= 64:
            assert b > r > g
            assert abs(r - 100) <= 24 and abs(g - 50) <= 24 and abs(b - 160) <= 40

    pink = Image.new("RGBA", (64, 64), (255, 0, 255, 255))
    ImageDraw.Draw(pink).rectangle([16, 16, 47, 47], fill=(255, 200, 210, 255))
    out_pink = SpriteManager._process_image(pink)
    assert out_pink.getpixel((32, 32)) == (255, 200, 210, 255)
    assert out_pink.getpixel((16, 16)) == (255, 200, 210, 255)
    assert out_pink.getpixel((0, 0))[3] == 0

def _opaque_bbox(img: Image.Image, min_alpha: int = 16):
    return SpriteManager._opaque_bbox(img, min_alpha=min_alpha)


def test_process_image_crops_props_with_padding():
    img = Image.new("RGBA", (64, 64), (255, 0, 255, 255))
    ImageDraw.Draw(img).rectangle([16, 20, 31, 51], fill=(40, 180, 50, 255))
    out = SpriteManager._process_image(img, object_name="Hero", description="a goblin")
    assert out.size == (64, 64)
    assert out.getpixel((0, 0))[3] == 0
    assert out.getpixel((63, 63))[3] == 0
    bbox = _opaque_bbox(out)
    assert bbox is not None
    left, top, right, bottom = bbox
    # Tall 1:2 content fits the inner 88% on the long side; the short side stays centered.
    assert 2 <= top <= 6
    assert 58 <= bottom <= 62
    assert abs(left - (64 - right)) <= 1
    assert (bottom - top) - (right - left) >= 8
    assert out.getpixel((32, 32))[:3] == (40, 180, 50)


def test_process_image_fills_full_frame_art_with_no_padding():
    img = Image.new("RGBA", (64, 64), (255, 0, 255, 255))
    ImageDraw.Draw(img).rectangle([2, 2, 61, 61], fill=(110, 110, 120, 255))
    out = SpriteManager._process_image(img, object_name="Hero", description="a goblin")
    assert out.size == (64, 64)
    opaque = [
        out.getpixel((x, y))
        for y in range(64)
        for x in range(64)
        if out.getpixel((x, y))[3] > 0
    ]
    assert len(opaque) == 64 * 64
    assert all(px == (110, 110, 120, 255) for px in opaque)


def test_process_image_ignores_object_name():
    """fill_cell is applied by the client; terrain-like names no longer change the cached PNG."""
    img = Image.new("RGBA", (64, 64), (255, 0, 255, 255))
    ImageDraw.Draw(img).rectangle([8, 8, 55, 55], fill=(110, 110, 120, 255))
    floor = SpriteManager._process_image(img.copy(), object_name="Floor", description="stone floor")
    prop = SpriteManager._process_image(img.copy(), object_name="Chest", description="a chest")
    assert floor.tobytes() == prop.tobytes()
    assert floor.getpixel((0, 0))[3] == 0
    assert not hasattr(SpriteManager, "_is_terrain")
    assert not hasattr(SpriteManager, "_TERRAIN_NAME_WORDS")


def test_is_full_frame():
    full = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(full).rectangle([1, 1, 62, 62], fill=(1, 2, 3, 255))
    blob = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    ImageDraw.Draw(blob).ellipse([10, 10, 53, 53], fill=(0, 0, 0, 255))
    assert SpriteManager._is_full_frame(full)
    assert not SpriteManager._is_full_frame(blob)
    assert not SpriteManager._is_full_frame(Image.new("RGBA", (64, 64), (0, 0, 0, 0)))
    assert not SpriteManager._is_full_frame(None)


def test_process_image_keys_uniform_corner_color():
    img = Image.new("RGBA", (64, 64), (20, 20, 20, 255))
    ImageDraw.Draw(img).rectangle([16, 16, 47, 47], fill=(200, 40, 40, 255))
    out = SpriteManager._process_image(img, object_name="Torch", description="a red banner")
    assert out.getpixel((0, 0))[3] == 0
    assert out.getpixel((63, 0))[3] == 0
    assert out.getpixel((32, 32))[:3] == (200, 40, 40)
    # The dark backdrop must not remain as a gutter around the banner.
    for y in range(64):
        for x in range(64):
            r, g, b, a = out.getpixel((x, y))
            if a > 0:
                assert (r, g, b) == (200, 40, 40)

