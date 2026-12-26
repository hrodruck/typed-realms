"""Language translation: BBCode stays intact, cache hits skip the model, Sprite View payload."""

from __future__ import annotations

import asyncio
import json

import pytest

from core.api.language import (
    TRANSLATION_REASONING_EFFORT,
    protect_bbcode,
    restore_bbcode,
    sprite_view_source,
    translate_batch,
    translate_render_fields,
    translate_sprite_view,
    translate_text,
    translation_cache_key,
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


@pytest.mark.asyncio
async def test_midgame_language_switch_standard_session(monkeypatch):
    monkeypatch.setenv("IMG_API_KEY", "test-key")
    from httpx import ASGITransport, AsyncClient

    from core.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        created = await client.post("/sessions", json={"language": "English"})
        assert created.status_code == 200
        sid = created.json()["session_id"]
        started = await client.post(
            f"/sessions/{sid}/start?use_mock=true&starting_level=00_one_tool",
            json={"language": "English"},
        )
        assert started.status_code == 200
        english = started.json()
        assert english["language"] == "English"
        english_instructions = english["player_instructions"]
        english_narrative = english["narrative"]
        objects = english["objects"]
        sample_name = next(iter(objects))
        english_sprite = objects[sample_name].get("sprite_description", "")

        switched = await client.post(f"/sessions/{sid}/language", json={"language": "  Español  "})
        assert switched.status_code == 200
        spanish = switched.json()
        assert spanish["language"] == "Español"
        assert spanish["player_instructions"].startswith("[Español] ")
        assert english_instructions in spanish["player_instructions"]
        if english_narrative:
            assert spanish["narrative"].startswith("[Español] ")
        assert spanish["sprite_view"][sample_name]["label"].startswith("[Español] ")
        # Canonical engine fields stay English.
        assert spanish["objects"][sample_name].get("sprite_description", "") == english_sprite

        later = await client.get(f"/sessions/{sid}/state")
        assert later.status_code == 200
        assert later.json()["language"] == "Español"
        assert later.json()["player_instructions"].startswith("[Español] ")

        turned = await client.post(
            f"/sessions/{sid}/command?use_mock=true",
            json={"command": "look around"},
        )
        assert turned.status_code == 200
        assert turned.json()["language"] == "Español"
        assert turned.json()["narrative"].startswith("[Español] ")


def _multi_objects():
    return {
        "TownWell": {
            "z_index": 40,
            "in_grid": True,
            "state": "stone well",
            "sprite_description": "round stone town well",
        },
        "NoticeBoard": {
            "z_index": 41,
            "in_grid": True,
            "state": "wooden board",
            "sprite_description": "oak notice board with pinned papers",
        },
        "TownElderMara": {
            "z_index": 50,
            "in_grid": True,
            "state": "waiting by the plaza",
            "sprite_description": "older woman in a dark shawl",
        },
    }


@pytest.mark.asyncio
async def test_render_fields_cold_start_uses_one_batched_llm_call(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSLATION_MOCK", "0")
    store = WorldStore(tmp_path / "lang.db")
    calls = []

    async def fake_batch(payload, language):
        calls.append(dict(payload))
        return {key: f"[{language}] {text}" for key, text in payload.items()}

    objects = _multi_objects()
    narrative = "You stand in Oakhaven Square."
    instructions = "Talk with townsfolk and read the notices."
    first = await translate_render_fields(
        narrative=narrative,
        player_instructions=instructions,
        objects=objects,
        language="Português (BR)",
        level_name="10_oakhaven_square",
        store=store,
        batch_translator=fake_batch,
    )
    assert len(calls) == 1
    assert len(calls[0]) == 2 + (2 * len(objects))
    assert first["narrative"] == "[Português (BR)] You stand in Oakhaven Square."
    assert first["player_instructions"].startswith("[Português (BR)] ")
    assert first["sprite_view"]["TownWell"]["label"] == "[Português (BR)] TownWell"
    assert first["sprite_view"]["NoticeBoard"]["description"].startswith("[Português (BR)] ")

    second = await translate_render_fields(
        narrative=narrative,
        player_instructions=instructions,
        objects=objects,
        language="Português (BR)",
        level_name="10_oakhaven_square",
        store=store,
        batch_translator=fake_batch,
    )
    assert len(calls) == 1
    assert second == first
    store.close()


@pytest.mark.asyncio
async def test_sprite_view_language_switch_batches_then_hits_cache(tmp_path):
    store = WorldStore(tmp_path / "lang.db")
    calls = []

    async def fake_batch(payload, language):
        calls.append((language, dict(payload)))
        return {key: f"[{language}] {text}" for key, text in payload.items()}

    objects = _multi_objects()
    first = await translate_sprite_view(
        objects, "Français", store=store, batch_translator=fake_batch
    )
    second = await translate_sprite_view(
        objects, "Français", store=store, batch_translator=fake_batch
    )
    assert len(calls) == 1
    assert first == second
    assert first["TownElderMara"]["label"] == "[Français] TownElderMara"
    store.close()


@pytest.mark.asyncio
async def test_batch_partial_or_failed_translation_falls_back_without_caching(tmp_path):
    store = WorldStore(tmp_path / "lang.db")
    items = {
        translation_cache_key("Town Well"): "Town Well",
        translation_cache_key("Oak door"): "Oak door",
        translation_cache_key("Notice Board"): "Notice Board",
    }

    async def partial(payload, language):
        first_key = next(iter(payload))
        return {first_key: f"[{language}] {payload[first_key]}"}

    partial_out = await translate_batch(
        items, "Español", store=store, batch_translator=partial
    )
    translated_keys = [key for key, value in partial_out.items() if value.startswith("[Español] ")]
    fallback_keys = [key for key, value in partial_out.items() if value == items[key]]
    assert len(translated_keys) == 1
    assert len(fallback_keys) == 2
    for key in translated_keys:
        assert store.get_translation(key, "Español") == partial_out[key]
    for key in fallback_keys:
        assert store.get_translation(key, "Español") is None

    async def boom(payload, language):
        raise RuntimeError("429 Too Many Requests")

    failed = await translate_batch(
        {"fail-key": "Keep this English"},
        "Deutsch",
        store=store,
        batch_translator=boom,
    )
    assert failed["fail-key"] == "Keep this English"
    assert store.get_translation("fail-key", "Deutsch") is None

    async def invalid(payload, language):
        return "not-json"

    invalid_out = await translate_batch(
        {"bad-json": "Still English"},
        "Deutsch",
        store=store,
        batch_translator=invalid,
    )
    assert invalid_out["bad-json"] == "Still English"
    assert store.get_translation("bad-json", "Deutsch") is None
    store.close()


@pytest.mark.asyncio
async def test_llm_batch_uses_low_reasoning_effort_and_parses_json(tmp_path, monkeypatch):
    monkeypatch.setenv("TRANSLATION_MOCK", "0")
    store = WorldStore(tmp_path / "lang.db")
    captured = {}

    class FakeClient:
        async def generate(self, prompt, model=None):
            captured["prompt"] = prompt
            start = prompt.rfind("{")
            payload = json.loads(prompt[start:])
            body = {key: f"[日本語] {text}" for key, text in payload.items()}
            return "```json\n" + json.dumps(body, ensure_ascii=False) + "\n```"

        async def close(self):
            captured["closed"] = True

    def fake_create(provider=None, default_provider="anthropic", *, model=None, reasoning_effort=None):
        captured["reasoning_effort"] = reasoning_effort
        return FakeClient()

    monkeypatch.setattr("core.llm.create_llm_client", fake_create)
    objects = _multi_objects()
    out = await translate_render_fields(
        narrative="You stand in Oakhaven Square.",
        player_instructions="Look around.",
        objects=objects,
        language="日本語",
        level_name="10_oakhaven_square",
        store=store,
    )
    assert captured["reasoning_effort"] == TRANSLATION_REASONING_EFFORT == "low"
    assert captured["closed"] is True
    assert out["sprite_view"]["TownWell"]["label"] == "[日本語] TownWell"
    assert out["narrative"] == "[日本語] You stand in Oakhaven Square."
    store.close()


@pytest.mark.asyncio
async def test_concurrent_cold_cache_shares_one_translation(tmp_path):
    store = WorldStore(tmp_path / "lang.db")
    started = asyncio.Event()
    release = asyncio.Event()
    calls = []

    async def slow_batch(payload, language):
        calls.append(dict(payload))
        started.set()
        await release.wait()
        return {key: f"[{language}] {text}" for key, text in payload.items()}

    items = {
        translation_cache_key("Town Well"): "Town Well",
        translation_cache_key("Oak door"): "Oak door",
    }
    first = asyncio.create_task(
        translate_batch(items, "Español", store=store, batch_translator=slow_batch)
    )
    await started.wait()
    second = asyncio.create_task(
        translate_batch(items, "Español", store=store, batch_translator=slow_batch)
    )
    await asyncio.sleep(0)
    release.set()
    out1, out2 = await asyncio.gather(first, second)
    assert len(calls) == 1
    assert out1 == out2
    assert out1[translation_cache_key("Town Well")] == "[Español] Town Well"
    store.close()


@pytest.mark.asyncio
async def test_translate_text_failure_is_not_cached(tmp_path):
    store = WorldStore(tmp_path / "lang.db")
    key = translation_cache_key("Town Well")

    async def empty(source: str, language: str) -> str:
        return ""

    failed = await translate_text("Town Well", "Français", store=store, translator=empty)
    assert failed == "Town Well"
    assert store.get_translation(key, "Français") is None

    async def boom(source: str, language: str) -> str:
        raise RuntimeError("translator down")

    raised = await translate_text("Town Well", "Français", store=store, translator=boom)
    assert raised == "Town Well"
    assert store.get_translation(key, "Français") is None

    async def placeholder(source: str, language: str) -> str:
        return ""

    again = await translate_text("Town Well", "Deutsch", store=store, translator=placeholder)
    assert again == "Town Well"
    assert store.get_translation(translation_cache_key("Town Well"), "Deutsch") is None
    store.close()


@pytest.mark.asyncio
async def test_llm_translate_failure_returns_empty(monkeypatch):
    monkeypatch.setenv("TRANSLATION_MOCK", "0")
    from core.api.language import _llm_translate

    async def no_client():
        return None

    monkeypatch.setattr("core.api.language._translation_client", no_client)
    assert await _llm_translate("Town Well", "Français") == ""
