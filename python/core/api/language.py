"""Player language: canonical English internals, edge translation, BBCode preserved."""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple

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

TranslateFn = Callable[[str, str], Awaitable[str]]

_translator: Optional[TranslateFn] = None


def set_translator(fn: Optional[TranslateFn]) -> None:
    """Tests inject a fake translator; production uses the LLM helper."""
    global _translator
    _translator = fn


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


async def _llm_translate(source: str, language: str) -> str:
    if os.getenv("TRANSLATION_MOCK", "").strip().lower() in ("1", "true", "on", "yes"):
        return f"[{language}] {source}"
    try:
        from core.llm import create_llm_client

        client = create_llm_client()
    except Exception:
        client = None
    if client is None:
        return f"[{language}] {source}"
    try:
        reply = await client.generate(translation_prompt(source, language))
    except Exception:
        return source
    finally:
        try:
            await client.close()
        except Exception:
            pass
    text = (reply or "").strip()
    if text.startswith("<response>"):
        text = text[len("<response>") :].strip()
    if text.endswith("</response>"):
        text = text[: -len("</response>")].strip()
    return text or source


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
    db = store or get_world_store()
    cached = db.get_translation(key, lang)
    if cached is not None:
        return cached
    protected, tags = protect_bbcode(text)
    fn = translator or _translator or _llm_translate
    translated = await fn(protected if tags else text, lang)
    restored = restore_bbcode(translated, tags) if tags else translated
    db.put_translation(key, lang, restored)
    return restored


async def translate_level_copy(
    level_name: str,
    field: str,
    source: str,
    language: str,
    *,
    store: Optional[WorldStore] = None,
    translator: Optional[TranslateFn] = None,
) -> str:
    prefix = f"{level_name}:{field}:{source_hash(source)}"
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


async def translate_sprite_view(
    objects: Dict[str, Any],
    language: str,
    *,
    store: Optional[WorldStore] = None,
    translator: Optional[TranslateFn] = None,
) -> Dict[str, Dict[str, str]]:
    """Player-facing Sprite View. Canonical keys and sprite_description stay English in objects."""
    source = sprite_view_source(objects)
    lang = normalize_language(language)
    if is_english(lang):
        return source
    out: Dict[str, Dict[str, str]] = {}
    db = store or get_world_store()
    for name, entry in source.items():
        label = await translate_text(
            entry["label"],
            lang,
            store=db,
            cache_key=translation_cache_key(entry["label"], prefix="sprite-label"),
            translator=translator,
        )
        desc = entry["description"]
        if desc:
            desc = await translate_text(
                desc,
                lang,
                store=db,
                cache_key=translation_cache_key(desc, prefix="sprite-desc"),
                translator=translator,
            )
        out[name] = {"label": label, "description": desc}
    return out


async def translate_render_fields(
    *,
    narrative: str,
    player_instructions: str,
    objects: Dict[str, Any],
    language: str,
    level_name: str = "",
    store: Optional[WorldStore] = None,
    translator: Optional[TranslateFn] = None,
) -> Dict[str, Any]:
    lang = normalize_language(language)
    db = store or get_world_store()
    narrative_out = await translate_text(narrative, lang, store=db, translator=translator)
    instructions_out = player_instructions
    if player_instructions:
        instructions_out = await translate_level_copy(
            level_name or "level",
            "PlayerInstructions",
            player_instructions,
            lang,
            store=db,
            translator=translator,
        )
    sprite_view = await translate_sprite_view(objects, lang, store=db, translator=translator)
    return {
        "narrative": narrative_out,
        "player_instructions": instructions_out,
        "sprite_view": sprite_view,
        "language": lang,
    }


def distinct_languages(values: Iterable[Any]) -> List[str]:
    seen = []
    for value in values:
        lang = normalize_language(value)
        if lang not in seen:
            seen.append(lang)
    return seen
