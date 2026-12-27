"""Player language: canonical English internals, edge translation, BBCode preserved."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from core.llm.json_extract import parse_json_object
from core.persistence.world_store import WorldStore, get_world_store

ENGLISH_NAMES = {
    "",
    "en",
    "eng",
    "english",
    "en-us",
    "en-gb",
    "en_us",
    "en_gb",
}

PRESET_LANGUAGES = (
    "English",
    "Português (BR)",
    "Español",
    "Français",
    "Deutsch",
    "日本語",
)

# BBCode the Player View and Sprite View may contain. Tags stay verbatim.
_BBCODE_RE = re.compile(
    r"\[(?:/)?(?:b|i|u|color(?:=[^\]]+)?)\]|\[lb\]|\[rb\]",
    re.IGNORECASE,
)

# Translation is a short rewrite, so keep the model on a cheap reasoning tier.
TRANSLATION_REASONING_EFFORT = "low"

TranslateFn = Callable[[str, str], Awaitable[str]]
BatchTranslateFn = Callable[[Dict[str, str], str], Awaitable[Mapping[str, Any]]]
BatchItem = Union[Tuple[str, str], Mapping[str, Any]]

_translator: Optional[TranslateFn] = None
_batch_translator: Optional[BatchTranslateFn] = None
# (cache_key, language) -> Future of the translated string, or None on failure.
_inflight: Dict[Tuple[str, str], "asyncio.Future[Optional[str]]"] = {}


def set_translator(fn: Optional[TranslateFn]) -> None:
    """Tests inject a fake translator; production uses the LLM helper."""
    global _translator
    _translator = fn


def set_batch_translator(fn: Optional[BatchTranslateFn]) -> None:
    """Tests inject a fake batched translator; production uses one LLM JSON call."""
    global _batch_translator
    _batch_translator = fn


def reset_translation_inflight() -> None:
    """Drop in-flight translation waiters (tests / process reset)."""
    _inflight.clear()


def normalize_language(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    if len(text) > 64:
        text = text[:64].strip()
    return text or "English"


def is_english(language: Any) -> bool:
    return normalize_language(language).lower() in ENGLISH_NAMES


def source_hash(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def translation_cache_key(source: str, *, prefix: str = "") -> str:
    digest = source_hash(source)
    return f"{prefix}:{digest}" if prefix else digest


def level_copy_cache_key(level_name: str, field: str, source: str) -> str:
    return f"{level_name}:{field}:{source_hash(source)}"


def protect_bbcode(text: str) -> Tuple[str, List[str]]:
    tags: List[str] = []

    def _keep(match: re.Match[str]) -> str:
        tags.append(match.group(0))
        return f"⟦BB{len(tags) - 1}⟧"

    return _BBCODE_RE.sub(_keep, text or ""), tags


def restore_bbcode(text: str, tags: List[str]) -> str:
    out = text or ""
    for i, tag in enumerate(tags):
        out = out.replace(f"⟦BB{i}⟧", tag)
        out = out.replace(f"[BB{i}]", tag)
    return out


def translation_prompt(source: str, language: str) -> str:
    protected, _tags = protect_bbcode(source)
    return (
        f"Translate the following game text into {language}.\n"
        "Keep every placeholder of the form ⟦BBn⟧ exactly as written; they are markup tags.\n"
        "Keep object ids, JSON keys, and proper names unchanged when they are identifiers.\n"
        "Return only the translated text, with no quotes or commentary.\n\n"
        f"{protected}"
    )


def batch_translation_prompt(items: Mapping[str, str], language: str) -> str:
    payload = json.dumps(dict(items), ensure_ascii=False, separators=(",", ":"))
    return (
        f"Translate each value in the following JSON object into {language}.\n"
        "Keep every JSON key unchanged.\n"
        "Keep every placeholder of the form ⟦BBn⟧ exactly as written; they are markup tags.\n"
        "Keep object ids and proper names unchanged when they are identifiers.\n"
        "Return only a JSON object with the same keys and the translated values. No commentary.\n\n"
        f"{payload}"
    )


def _strip_model_text(reply: str) -> str:
    text = (reply or "").strip()
    if text.startswith("<response>"):
        text = text[len("<response>") :].strip()
    if text.endswith("</response>"):
        text = text[: -len("</response>")].strip()
    return text


def _translation_mock_enabled() -> bool:
    return os.getenv("TRANSLATION_MOCK", "").strip().lower() in ("1", "true", "on", "yes")


async def _translation_client():
    from core.llm import create_llm_client

    return create_llm_client(reasoning_effort=TRANSLATION_REASONING_EFFORT)


async def _llm_translate(source: str, language: str) -> str:
    if _translation_mock_enabled():
        return f"[{language}] {source}"
    try:
        client = await _translation_client()
    except Exception:
        client = None
    if client is None:
        return ""
    try:
        reply = await client.generate(translation_prompt(source, language))
    except Exception:
        return ""
    finally:
        try:
            await client.close()
        except Exception:
            pass
    text = _strip_model_text(reply)
    return text if text else ""


async def _llm_translate_batch(items: Dict[str, str], language: str) -> Dict[str, str]:
    """Translate many strings in one LLM call. Missing keys mean the caller should fall back."""
    if not items:
        return {}
    if _translation_mock_enabled():
        return {key: f"[{language}] {text}" for key, text in items.items()}
    try:
        client = await _translation_client()
    except Exception:
        return {}
    if client is None:
        return {}
    try:
        reply = await client.generate(batch_translation_prompt(items, language))
    except Exception:
        return {}
    finally:
        try:
            await client.close()
        except Exception:
            pass
    parsed = parse_json_object(_strip_model_text(reply))
    if not isinstance(parsed, dict):
        return {}
    out: Dict[str, str] = {}
    for key in items:
        value = parsed.get(key)
        if isinstance(value, str) and value.strip():
            out[key] = value.strip()
    return out


def _normalize_batch_items(
    items: Union[Mapping[str, str], Sequence[BatchItem], Iterable[BatchItem]],
) -> List[Tuple[str, str]]:
    """Accept cache_key -> source, (cache_key, source) pairs, or {cache_key, source_text} dicts."""
    raw: Iterable[Any]
    if isinstance(items, Mapping):
        raw = items.items()
    else:
        raw = items
    out: List[Tuple[str, str]] = []
    seen = set()
    for entry in raw:
        if isinstance(entry, Mapping):
            key = str(entry.get("cache_key") or entry.get("key") or "")
            text = entry.get("source_text", entry.get("text", entry.get("source", "")))
        elif isinstance(entry, (tuple, list)) and len(entry) >= 2:
            key = str(entry[0] or "")
            text = entry[1]
        else:
            continue
        source = "" if text is None else str(text)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append((key, source))
    return out


def _usable_translation(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


async def translate_batch(
    items: Union[Mapping[str, str], Sequence[BatchItem], Iterable[BatchItem]],
    language: str,
    *,
    store: Optional[WorldStore] = None,
    translator: Optional[TranslateFn] = None,
    batch_translator: Optional[BatchTranslateFn] = None,
) -> Dict[str, str]:
    """Translate many player-facing strings. Cache hits skip the model.

    Uncached strings go out in one batched LLM call. Failed or missing keys fall
    back to the English source and are not written to SQLite.
    """
    lang = normalize_language(language)
    normalized = _normalize_batch_items(items)
    results: Dict[str, str] = {}
    if is_english(lang):
        return {key: text for key, text in normalized}

    db = store or get_world_store()
    pending: List[Tuple[str, str, str, List[str]]] = []
    waiting: List[Tuple[str, str, "asyncio.Future[Optional[str]]"]] = []
    owned: List[str] = []
    loop = asyncio.get_running_loop()
    for key, text in normalized:
        if not text:
            results[key] = text
            continue
        cached = db.get_translation(key, lang)
        if cached is not None:
            results[key] = cached
            continue
        inflight_key = (key, lang)
        existing = _inflight.get(inflight_key)
        if existing is not None:
            waiting.append((key, text, existing))
            continue
        fut: asyncio.Future[Optional[str]] = loop.create_future()
        _inflight[inflight_key] = fut
        owned.append(key)
        protected, tags = protect_bbcode(text)
        pending.append((key, text, protected if tags else text, tags))

    try:
        if pending:
            fn = translator or _translator
            batch_fn = batch_translator or _batch_translator
            translated_by_key: Dict[str, str] = {}

            if fn is not None and batch_fn is None:
                for key, _source, prompt_text, _tags in pending:
                    try:
                        raw = await fn(prompt_text, lang)
                    except Exception:
                        raw = ""
                    usable = _usable_translation(raw)
                    if usable is not None:
                        translated_by_key[key] = usable
            else:
                payload = {str(i): prompt_text for i, (_key, _source, prompt_text, _tags) in enumerate(pending)}
                try:
                    raw_map = await (batch_fn or _llm_translate_batch)(payload, lang)
                except Exception:
                    raw_map = {}
                if not isinstance(raw_map, Mapping):
                    raw_map = {}
                for i, (key, _source, _prompt_text, _tags) in enumerate(pending):
                    usable = _usable_translation(raw_map.get(str(i)))
                    if usable is None:
                        usable = _usable_translation(raw_map.get(key))
                    if usable is not None:
                        translated_by_key[key] = usable

            for key, source, _prompt_text, tags in pending:
                raw = translated_by_key.get(key)
                usable_out: Optional[str] = None
                if raw is not None:
                    restored = restore_bbcode(raw, tags) if tags else raw
                    usable_out = _usable_translation(restored)
                if usable_out is None:
                    results[key] = source
                else:
                    db.put_translation(key, lang, usable_out)
                    results[key] = usable_out
                fut = _inflight.get((key, lang))
                if fut is not None and not fut.done():
                    fut.set_result(usable_out)

        for key, source, fut in waiting:
            try:
                shared = await fut
            except Exception:
                shared = None
            cached = db.get_translation(key, lang)
            if cached is not None:
                results[key] = cached
            elif isinstance(shared, str) and shared.strip():
                results[key] = shared
            else:
                results[key] = source
        return results
    finally:
        for key in owned:
            fut = _inflight.pop((key, lang), None)
            if fut is not None and not fut.done():
                fut.set_result(None)


async def translate_text(
    source: str,
    language: str,
    *,
    store: Optional[WorldStore] = None,
    cache_key: Optional[str] = None,
    translator: Optional[TranslateFn] = None,
) -> str:
    """Translate player-facing text. English and empty strings pass through. Cache hits skip the model."""
    text = source or ""
    lang = normalize_language(language)
    if not text or is_english(lang):
        return text
    key = cache_key or translation_cache_key(text)
    translated = await translate_batch(
        [(key, text)],
        lang,
        store=store,
        translator=translator,
    )
    return translated.get(key, text)


async def translate_level_copy(
    level_name: str,
    field: str,
    source: str,
    language: str,
    *,
    store: Optional[WorldStore] = None,
    translator: Optional[TranslateFn] = None,
) -> str:
    prefix = level_copy_cache_key(level_name, field, source)
    return await translate_text(
        source,
        language,
        store=store,
        cache_key=prefix,
        translator=translator,
    )


def sprite_view_source(objects: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    """Canonical English Sprite View payload: label is the object key, description is looks or state."""
    view: Dict[str, Dict[str, str]] = {}
    if not isinstance(objects, dict):
        return view
    for name, obj in objects.items():
        if not isinstance(name, str) or not name:
            continue
        desc = ""
        if isinstance(obj, dict):
            sd = obj.get("sprite_description", "")
            st = obj.get("state", "")
            if isinstance(sd, str) and sd.strip():
                desc = sd
            elif isinstance(st, str):
                desc = st
        view[name] = {"label": name, "description": desc}
    return view


def _sprite_view_batch_items(source: Dict[str, Dict[str, str]]) -> List[Tuple[str, str]]:
    items: List[Tuple[str, str]] = []
    for entry in source.values():
        items.append((translation_cache_key(entry["label"], prefix="sprite-label"), entry["label"]))
        if entry["description"]:
            items.append(
                (translation_cache_key(entry["description"], prefix="sprite-desc"), entry["description"])
            )
    return items


def _sprite_view_from_translations(
    source: Dict[str, Dict[str, str]],
    translated: Mapping[str, str],
) -> Dict[str, Dict[str, str]]:
    out: Dict[str, Dict[str, str]] = {}
    for name, entry in source.items():
        label_key = translation_cache_key(entry["label"], prefix="sprite-label")
        desc = entry["description"]
        desc_out = desc
        if desc:
            desc_key = translation_cache_key(desc, prefix="sprite-desc")
            desc_out = translated.get(desc_key, desc)
        out[name] = {
            "label": translated.get(label_key, entry["label"]),
            "description": desc_out,
        }
    return out


async def translate_sprite_view(
    objects: Dict[str, Any],
    language: str,
    *,
    store: Optional[WorldStore] = None,
    translator: Optional[TranslateFn] = None,
    batch_translator: Optional[BatchTranslateFn] = None,
) -> Dict[str, Dict[str, str]]:
    """Player-facing Sprite View. Canonical keys and sprite_description stay English in objects."""
    source = sprite_view_source(objects)
    lang = normalize_language(language)
    if is_english(lang):
        return source
    db = store or get_world_store()
    translated = await translate_batch(
        _sprite_view_batch_items(source),
        lang,
        store=db,
        translator=translator,
        batch_translator=batch_translator,
    )
    return _sprite_view_from_translations(source, translated)


async def translate_render_fields(
    *,
    narrative: str,
    player_instructions: str,
    objects: Dict[str, Any],
    language: str,
    level_name: str = "",
    suggestion: str = "",
    pending_actions: str = "",
    store: Optional[WorldStore] = None,
    translator: Optional[TranslateFn] = None,
    batch_translator: Optional[BatchTranslateFn] = None,
) -> Dict[str, Any]:
    lang = normalize_language(language)
    source = sprite_view_source(objects)
    if is_english(lang):
        return {
            "narrative": narrative,
            "player_instructions": player_instructions,
            "sprite_view": source,
            "suggestion": suggestion,
            "pending_actions": pending_actions,
            "language": lang,
        }
    db = store or get_world_store()
    items: List[Tuple[str, str]] = []
    narrative_key = translation_cache_key(narrative) if narrative else ""
    if narrative:
        items.append((narrative_key, narrative))
    instructions_key = ""
    if player_instructions:
        instructions_key = level_copy_cache_key(
            level_name or "level",
            "PlayerInstructions",
            player_instructions,
        )
        items.append((instructions_key, player_instructions))
    suggestion_key = translation_cache_key(suggestion) if suggestion else ""
    if suggestion:
        items.append((suggestion_key, suggestion))
    pending_key = translation_cache_key(pending_actions) if pending_actions else ""
    if pending_actions:
        items.append((pending_key, pending_actions))
    items.extend(_sprite_view_batch_items(source))
    translated = await translate_batch(
        items,
        lang,
        store=db,
        translator=translator,
        batch_translator=batch_translator,
    )
    narrative_out = translated.get(narrative_key, narrative) if narrative else narrative
    instructions_out = (
        translated.get(instructions_key, player_instructions)
        if player_instructions
        else player_instructions
    )
    suggestion_out = translated.get(suggestion_key, suggestion) if suggestion else suggestion
    pending_out = translated.get(pending_key, pending_actions) if pending_actions else pending_actions
    return {
        "narrative": narrative_out,
        "player_instructions": instructions_out,
        "sprite_view": _sprite_view_from_translations(source, translated),
        "suggestion": suggestion_out,
        "pending_actions": pending_out,
        "language": lang,
    }


def distinct_languages(values: Iterable[Any]) -> List[str]:
    seen = []
    for value in values:
        lang = normalize_language(value)
        if lang not in seen:
            seen.append(lang)
    return seen
