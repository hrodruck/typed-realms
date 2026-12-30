"""Sprite previews for the level editor: separate budget, free cache reads, picks that
players see while the description matches, and the editor-only sprite_id kept out of prompts."""

from __future__ import annotations

import base64
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

import core.main as main_module
from core.prompts.prompt_builder import build_turn_prompt_v2
from core.sprites import preview
from core.sprites.appearance_catalog import CatalogHit

BRT = timezone(timedelta(hours=-3))


class _Clock:
    def __init__(self, when: datetime):
        self.when = when

    def __call__(self) -> datetime:
        return self.when


class _Result:
    def __init__(self, image=None, rejected=False):
        self.image = image
        self.rejected = rejected


class FakeCatalog:
    def __init__(self):
        self.hits: dict[str, CatalogHit] = {}

    def lookup(self, key, description, files_ready):
        return self.hits.get(key)


class FakeManager:
    """Just the SpriteManager surface preview.py touches."""

    def __init__(self, cache_dir: Path):
        self.cache_dir = cache_dir
        self._catalog = FakeCatalog()
        self.imagine_calls = 0
        self.registered: list = []
        self.next_result = _Result(Image.new("RGBA", (512, 512), (40, 120, 200, 255)))

    def _get_cache_key(self, name, description, fill_cell=False):
        key = f"{name}_{abs(hash(description.lower())) % 10000}"
        return f"{key}_fill" if fill_cell else key

    def _paths_for_key(self, key):
        return self.cache_dir / f"{key}.png", self.cache_dir / f"{key}_highres.png"

    def _real_files(self, key):
        low, high = self._paths_for_key(key)
        return low.exists() and high.exists()

    async def _call_imagine(self, description, fill_cell=False):
        self.imagine_calls += 1
        return self.next_result

    async def register_sprite(self, object_name, description, low, high, fill_cell=False):
        self.registered.append((object_name, description, low, high))
        return True

    async def _decide(self, *a, **kw):  # the appearance matcher's entry point
        raise AssertionError("sprite previews must not use the appearance matcher")

    def add_cached(self, name, description):
        key = self._get_cache_key(name, description)
        low, high = self._paths_for_key(key)
        Image.new("RGBA", (64, 64), (1, 2, 3, 255)).save(low)
        Image.new("RGBA", (256, 256), (1, 2, 3, 255)).save(high)
        self._catalog.hits[key] = CatalogHit(key, description, None)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SPRITE_PICKS_DIR", str(tmp_path / "picks"))
    (tmp_path / "cache").mkdir()
    quota = preview.make_preview_quota(path=tmp_path / "sprite_preview_quota.json", limit_usd=0.20)
    return FakeManager(tmp_path / "cache"), quota, tmp_path


def _size(b64: str) -> tuple[int, int]:
    return Image.open(io.BytesIO(base64.b64decode(b64))).size


async def test_cached_sprite_is_free(env):
    mgr, quota, _ = env
    mgr.add_cached("Floor", "gray stone floor")
    result = await preview.preview_sprite(mgr=mgr, object_name="Floor", description="gray stone floor", regenerate=False, quota=quota)
    assert result.source == "cache" and result.sprite_id == ""
    assert mgr.imagine_calls == 0 and quota.status().spent_usd == 0


async def test_generate_charges_the_preview_budget_and_saves_a_pick(env):
    mgr, quota, _ = env
    result = await preview.preview_sprite(mgr=mgr, object_name="Hero", description="knight without helmet", regenerate=False, quota=quota, cost_usd=0.07)
    assert result.source == "generated" and preview.is_sprite_id(result.sprite_id)
    assert _size(result.image_b64) == (256, 256) and _size(result.thumb_b64) == (64, 64)
    assert quota.status().spent_usd == pytest.approx(0.07)
    # Asking again with the pick is free and returns the same pick.
    again = await preview.preview_sprite(mgr=mgr, object_name="Hero", description="Knight without helmet.", regenerate=False, current_sprite_id=result.sprite_id, quota=quota)
    assert again.source == "pick" and again.sprite_id == result.sprite_id and mgr.imagine_calls == 1


async def test_regenerate_always_draws_and_budget_runs_out(env):
    mgr, quota, _ = env
    mgr.add_cached("Floor", "gray stone floor")
    ids = set()
    for _ in range(2):
        r = await preview.preview_sprite(mgr=mgr, object_name="Floor", description="gray stone floor", regenerate=True, quota=quota, cost_usd=0.10)
        ids.add(r.sprite_id)
    assert len(ids) == 2 and mgr.imagine_calls == 2
    with pytest.raises(preview.PreviewBudgetExhausted):
        await preview.preview_sprite(mgr=mgr, object_name="Floor", description="gray stone floor", regenerate=True, quota=quota, cost_usd=0.10)
    assert mgr.imagine_calls == 2


async def test_refused_wording_is_not_charged(env):
    mgr, quota, _ = env
    mgr.next_result = _Result(None, rejected=True)
    with pytest.raises(preview.PreviewUnavailable, match="refused"):
        await preview.preview_sprite(mgr=mgr, object_name="Thing", description="odd thing", regenerate=True, quota=quota)
    assert quota.status().spent_usd == 0


async def test_bad_input(env):
    mgr, quota, _ = env
    with pytest.raises(preview.PreviewError):
        await preview.preview_sprite(mgr=mgr, object_name="Bad Name", description="x", regenerate=False, quota=quota)
    with pytest.raises(preview.PreviewError):
        await preview.preview_sprite(mgr=mgr, object_name="Ok", description="   ", regenerate=False, quota=quota)


async def test_pick_applies_only_while_description_matches(env):
    mgr, quota, _ = env
    r = await preview.preview_sprite(mgr=mgr, object_name="Goblin", description="green goblin", regenerate=True, quota=quota, cost_usd=0)
    assert preview.pick_paths_for({"sprite_id": r.sprite_id, "sprite_description": "Green goblin."}) is not None
    assert preview.pick_paths_for({"sprite_id": r.sprite_id, "sprite_description": "goblin corpse"}) is None
    assert preview.pick_paths_for({"sprite_id": "../etc/passwd", "sprite_description": "green goblin"}) is None
    objs = {"Goblin": {"sprite_id": r.sprite_id, "sprite_description": "green goblin"}, "Floor": {"sprite_description": "x"}}
    assert preview.pinned_names(objs) == {"Goblin"}
    thumbs = preview.cached_thumbnails(mgr, objs)
    assert thumbs["Goblin"]["source"] == "pick" and "Floor" not in thumbs


def test_separate_quota_file_and_daily_history(tmp_path):
    clock = _Clock(datetime(2026, 11, 19, 23, 50, tzinfo=BRT))
    path = tmp_path / "sprite_preview_quota.json"
    q = preview.make_preview_quota(path=path, limit_usd=2.5, clock=clock)
    q.record_cost(0.07)
    assert json.loads(path.read_text())["spent_usd"] == pytest.approx(0.07)
    clock.when = datetime(2026, 11, 20, 0, 5, tzinfo=BRT)
    assert q.status().spent_usd == 0
    history = (tmp_path / "sprite_preview_quota_history.jsonl").read_text().splitlines()
    assert json.loads(history[-1]) == {"day": "2026-11-19", "spent_usd": 0.07, "calls": 1}


def test_default_budget_and_file(monkeypatch, tmp_path):
    monkeypatch.delenv("SPRITE_PREVIEW_DAILY_USD", raising=False)
    monkeypatch.setenv("PERSISTENT_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SPRITE_PREVIEW_QUOTA_FILE", raising=False)
    q = preview.make_preview_quota()
    assert q.limit_usd == 2.50
    assert q.path == tmp_path / "sprite_preview_quota.json"


def test_sprite_id_is_kept_out_of_the_turn_prompt():
    level = {
        "objects": {"Floor": {"z_index": 10, "in_grid": True, "state": "s", "sprite_description": "d", "sprite_id": "pick_0123456789abcdef"}},
        "grid": [["Floor"]],
        "behaviors": {"General": "x"},
    }
    prompt = build_turn_prompt_v2(level, "look")
    assert "pick_0123456789abcdef" not in prompt and "sprite_id" not in prompt
    assert '"sprite_description": "d"' in prompt


def test_endpoints(env, monkeypatch):
    mgr, quota, _ = env
    monkeypatch.setattr(main_module, "_sprite_manager_or_none", lambda: mgr)
    monkeypatch.setattr(main_module.sprite_preview, "get_preview_quota", lambda: quota)
    monkeypatch.setenv("SPRITE_PREVIEW_COST_USD", "0.20")
    client = TestClient(main_module.app)
    assert client.get("/levels/sprite-preview/budget").json()["budget"]["limit_usd"] == 0.20
    r = client.post("/levels/sprite-preview", json={"object_name": "Hero", "sprite_description": "knight", "regenerate": True})
    assert r.status_code == 200 and r.json()["source"] == "generated"
    sid = r.json()["sprite_id"]
    r2 = client.post("/levels/sprite-preview", json={"object_name": "Hero", "sprite_description": "knight", "regenerate": True})
    assert r2.status_code == 429 and r2.json()["error"] == "quota_exhausted"
    cached = client.post("/levels/sprite-preview/cached", json={"objects": {"Hero": {"sprite_description": "knight", "sprite_id": sid}}})
    assert cached.json()["sprites"]["Hero"]["source"] == "pick"
    assert client.post("/levels/sprite-preview", json={"object_name": "Bad Name", "sprite_description": "k"}).status_code == 400


async def test_existing_only_returns_the_256_px_sprite_and_never_draws(env):
    mgr, quota, _ = env
    mgr.add_cached("Floor", "gray stone floor")
    full = await preview.preview_sprite(mgr=mgr, object_name="Floor", description="gray stone floor", regenerate=False, quota=quota, existing_only=True)
    assert full.source == "cache" and _size(full.image_b64) == (256, 256)
    with pytest.raises(preview.PreviewNotFound):
        await preview.preview_sprite(mgr=mgr, object_name="Frog", description="a moss-covered stone frog", regenerate=False, quota=quota, existing_only=True)
    assert mgr.imagine_calls == 0 and quota.status().spent_usd == 0


def test_existing_only_endpoint_is_404_when_missing(env, monkeypatch):
    mgr, quota, _ = env
    monkeypatch.setattr(main_module, "_sprite_manager_or_none", lambda: mgr)
    monkeypatch.setattr(main_module.sprite_preview, "get_preview_quota", lambda: quota)
    client = TestClient(main_module.app)
    r = client.post("/levels/sprite-preview", json={"object_name": "Frog", "sprite_description": "frog", "existing_only": True})
    assert r.status_code == 404 and mgr.imagine_calls == 0


class _TripwireJudge:
    def __init__(self):
        self.calls = 0

    async def same_appearance(self, description, candidates):
        self.calls += 1
        return {}


async def test_preview_never_uses_the_appearance_matcher(env):
    """On purpose: a builder may want a different picture for an object that only sounds like
    one already drawn. Fetch (miss and hit) and Draw a new version never ask the matcher."""
    mgr, quota, _ = env
    mgr._judge = _TripwireJudge()
    mgr.add_cached("Floor", "gray stone floor")
    await preview.preview_sprite(mgr=mgr, object_name="Floor", description="gray stone floor", regenerate=False, quota=quota)
    await preview.preview_sprite(mgr=mgr, object_name="Rug", description="grey stone floor tile", regenerate=False, quota=quota)
    await preview.preview_sprite(mgr=mgr, object_name="Floor", description="gray stone floor", regenerate=True, quota=quota)
    assert mgr._judge.calls == 0 and mgr.imagine_calls == 2


async def test_generated_pick_is_shared_with_the_cache(env):
    mgr, quota, _ = env
    result = await preview.preview_sprite(mgr=mgr, object_name="Hero", description="knight without helmet", regenerate=False, quota=quota)
    assert len(mgr.registered) == 1
    name, desc, low, high = mgr.registered[0]
    assert (name, desc) == ("Hero", "knight without helmet")
    assert low.name == f"{result.sprite_id}.png" and high.name == f"{result.sprite_id}_highres.png"
