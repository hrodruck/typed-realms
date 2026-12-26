"""Language translation: BBCode stays intact, cache hits skip the model, Sprite View payload."""

from __future__ import annotations

import pytest

from core.api.language import (
    protect_bbcode,
    restore_bbcode,
    sprite_view_source,
    translate_sprite_view,
    translate_text,
)
from core.persistence.world_store import WorldStore


@pytest.mark.asyncio
async def test_bbcode_preserved_across_translation(tmp_path):
    store = WorldStore(tmp_path / "lang.db")
    calls = []

    async def fake(source: str, language: str) -> str:
        calls.append(source)
        return source.replace("Hello", "Hola").replace("door", "puerta")

    text = "Hello [b]door[/b] and [color=orange]ram[/color]."
    out = await translate_text(text, "Español", store=store, translator=fake)
    assert "[b]" in out and "[/b]" in out
    assert "[color=orange]" in out and "[/color]" in out
    assert "Hola" in out and "puerta" in out
    assert "⟦BB" not in out
    assert calls and "⟦BB" in calls[0]
    store.close()


@pytest.mark.asyncio
async def test_translation_cache_hit_skips_model(tmp_path):
    store = WorldStore(tmp_path / "lang.db")
    calls = []

    async def fake(source: str, language: str) -> str:
        calls.append((source, language))
        return f"{language}:{source}"

    first = await translate_text("Town Well", "Français", store=store, translator=fake)
    second = await translate_text("Town Well", "Français", store=store, translator=fake)
    assert first == second == "Français:Town Well"
    assert len(calls) == 1
    store.close()


@pytest.mark.asyncio
async def test_sprite_view_translation_payload(tmp_path):
    store = WorldStore(tmp_path / "lang.db")

    async def fake(source: str, language: str) -> str:
        return f"[{language}] {source}"

    objects = {
        "TownWell": {
            "z_index": 40,
            "in_grid": True,
            "state": "stone well",
            "sprite_description": "round stone town well",
        }
    }
    english = sprite_view_source(objects)
    assert english["TownWell"]["label"] == "TownWell"
    assert english["TownWell"]["description"] == "round stone town well"
    translated = await translate_sprite_view(objects, "Deutsch", store=store, translator=fake)
    assert translated["TownWell"]["label"] == "[Deutsch] TownWell"
    assert translated["TownWell"]["description"] == "[Deutsch] round stone town well"
    # Canonical object fields stay English for sprite caching.
    assert objects["TownWell"]["sprite_description"] == "round stone town well"
    store.close()


def test_protect_restore_roundtrip():
    src = "See [i]this[/i] and [color=cyan]sky[/color]."
    protected, tags = protect_bbcode(src)
    assert "[i]" not in protected
    assert restore_bbcode(protected, tags) == src
