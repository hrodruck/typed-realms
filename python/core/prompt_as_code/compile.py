"""Compile a room's base text into one deterministic program string.

The program depends on behaviors, glossary, contracts, compile mode, and config.
It does not depend on the grid, objects, or the command. Callers cache it and
place it in the prompt before that per-turn state.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Mapping

from .config import PromptAsCodeConfig

# Whole-guard facts. Anything else is dynamic and is kept: dropping on a guess
# would delete a rule the model still needs.
_ALWAYS = {"", "sempre", "always"}
_NEVER = {"nunca", "never"}
_TICK_GUARDS = {
    "quando o modo é tick",
    "quando o modo e tick",
    "when the mode is tick",
    "when mode is tick",
}
_TURN_GUARDS = {
    "quando o modo é turno",
    "quando o modo e turno",
    "when the mode is turn",
    "when mode is turn",
}

_PROSE_FIELDS = ("definition", "role", "definition_en", "role_en")
_LIST_FIELDS = ("invariants", "invariants_en")

_PROGRAM_INTRO = (
    "### Program\n"
    "This is the whole program for this call. A rule is inert outside its When. "
    'When "always" means the rule is always active. '
    "A concept is not a closed list of values; the world may hold instances the text never names. "
    "Only the owner of a concept may prescribe it. Any other rule may read it and must preserve "
    "its invariants."
)

_PLAIN_INTRO = (
    "### Program\n"
    "This room has no glossary and no rule contracts. Each block is one rule, in order. "
    "Follow the text."
)

_cache: dict[str, str] = {}


def clear_compile_cache() -> None:
    _cache.clear()


def alpha_rename(text: str, rename: tuple[tuple[str, str], ...] = ()) -> str:
    """Replace whole terms. An empty map is a no-op.

    Longer sources win, so a later pair cannot rewrite the replacement of an
    earlier, shorter one inside the same pass. Rule ids are not passed through
    here on purpose.
    """
    if not text or not rename:
        return text
    ordered = sorted(
        (pair for pair in rename if pair[0]),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )
    for source, target in ordered:
        text = re.sub(
            rf"(?<![A-Za-z0-9_]){re.escape(source)}(?![A-Za-z0-9_])",
            lambda _match, replacement=target: replacement,
            text,
        )
    return text


def compile_program(
    behaviors: Mapping[str, Any],
    glossary: Mapping[str, Any] | None,
    contracts: Mapping[str, Any] | None,
    *,
    mode: str = "turn",
    config: PromptAsCodeConfig | None = None,
) -> str:
    """Return the static program. `mode` is \"turn\" or \"tick\"."""
    config = config or PromptAsCodeConfig()
    mode = "tick" if mode == "tick" else "turn"
    rules = _rule_pairs(behaviors)
    concepts = _coerce_glossary(glossary)
    contract_map = contracts if isinstance(contracts, dict) else {}
    if not concepts and not contract_map:
        return _plain_program(rules, config.rename)

    concepts = _renamed_glossary(concepts, config.rename)
    kept = _kept_rules(rules, contract_map, mode=mode, config=config)
    if config.show_headers:
        blocks = [_PROGRAM_INTRO]
    else:
        blocks = [
            "### Program\n"
            "This is the whole program for this call. A concept is not a closed list of values; "
            "the world may hold instances the text never names."
        ]
    declared: set[str] = set()
    names = list(concepts)
    for name, quando, prescribes, text in kept:
        for concept in _needs(name, quando, prescribes, text, concepts):
            _emit_concept(concept, concepts, names, declared, blocks, config, set())
        blocks.append(_rule_block(name, quando, prescribes, text, config.show_headers))
    if len(blocks) == 1:
        blocks.append("(no rules)")
    return "\n\n".join(blocks) + "\n"


def cached_program(
    behaviors: Mapping[str, Any],
    glossary: Mapping[str, Any] | None,
    contracts: Mapping[str, Any] | None,
    *,
    mode: str = "turn",
    config: PromptAsCodeConfig | None = None,
) -> str:
    """Compile once per base text, mode, and config. Later calls reuse the string."""
    config = config or PromptAsCodeConfig()
    mode = "tick" if mode == "tick" else "turn"
    payload = {
        "mode": mode,
        "behaviors": _rule_pairs(behaviors),
        "glossary": _coerce_glossary(glossary),
        "contracts": contracts if isinstance(contracts, dict) else {},
        "config": config.fingerprint(),
    }
    key = hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    hit = _cache.get(key)
    if hit is not None:
        return hit
    text = compile_program(behaviors, glossary, contracts, mode=mode, config=config)
    _cache[key] = text
    return text


def guard_is_static_false(quando: str, *, mode: str) -> bool:
    """True only when the whole guard is false without looking at this turn."""
    key = " ".join((quando or "").strip().lower().split())
    if key in _ALWAYS:
        return False
    if key in _NEVER:
        return True
    if key in _TICK_GUARDS:
        return mode != "tick"
    if key in _TURN_GUARDS:
        return mode != "turn"
    return False


def _plain_program(rules: list[tuple[str, str]], rename: tuple[tuple[str, str], ...]) -> str:
    blocks = [_PLAIN_INTRO]
    if not rules:
        blocks.append("(no rules)")
    for name, text in rules:
        blocks.append(f"### Rule {name}\n{alpha_rename(text, rename).strip()}")
    return "\n\n".join(blocks) + "\n"


def _kept_rules(
    rules: list[tuple[str, str]],
    contracts: Mapping[str, Any],
    *,
    mode: str,
    config: PromptAsCodeConfig,
) -> list[tuple[str, str, list[str], str]]:
    kept: list[tuple[str, str, list[str], str]] = []
    for name, text in rules:
        quando, prescribes = _contract_of(name, contracts.get(name))
        quando = alpha_rename(quando, config.rename)
        prescribes = [alpha_rename(item, config.rename) for item in prescribes]
        text = alpha_rename(text, config.rename)
        if config.drop_static_false and guard_is_static_false(quando, mode=mode):
            continue
        kept.append((name, quando, prescribes, text))
    return kept


def _contract_of(rule_name: str, raw: Any) -> tuple[str, list[str]]:
    if not isinstance(raw, dict):
        return "always", []
    quando = raw.get("When", raw.get("when", raw.get("Quando", raw.get("quando", "always"))))
    if not isinstance(quando, str) or not quando.strip():
        quando = "always"
    prescribes = raw.get(
        "Prescribes", raw.get("prescribes", raw.get("Prescreve", raw.get("prescreve", [])))
    )
    return quando.strip(), _prescribes(prescribes)


def _prescribes(raw: Any) -> list[str]:
    if isinstance(raw, str):
        parts = [part.strip() for part in raw.split(",")]
        return [part for part in parts if part and part.lower() not in {"nenhum", "none"}]
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    return []


def _needs(
    rule_name: str,
    quando: str,
    prescribes: list[str],
    text: str,
    concepts: Mapping[str, dict[str, Any]],
) -> list[str]:
    needed: list[str] = []

    def add(name: str) -> None:
        if name in concepts and name not in needed:
            needed.append(name)

    for name in prescribes:
        add(name)
    for name, entry in concepts.items():
        if entry.get("owner") == rule_name:
            add(name)
    for name in _mentions(f"{quando}\n{text}", list(concepts)):
        add(name)
    return needed


def _emit_concept(
    name: str,
    concepts: Mapping[str, dict[str, Any]],
    names: list[str],
    declared: set[str],
    blocks: list[str],
    config: PromptAsCodeConfig,
    stack: set[str],
) -> None:
    if name in declared or name in stack or name not in concepts:
        return
    stack.add(name)
    entry = concepts[name]
    prose = _prose_for_mentions(entry, config.glossary_prose)
    for dep in _mentions(prose, names):
        if dep != name:
            _emit_concept(dep, concepts, names, declared, blocks, config, stack)
    stack.remove(name)
    if name in declared:
        return
    blocks.append(_concept_block(name, entry, config.glossary_prose))
    declared.add(name)


def _concept_block(name: str, entry: Mapping[str, Any], prose: str) -> str:
    lines = [
        f"### Concept {name}",
        f"Definition: {_as_text(_prose_value(entry, 'definition', prose))}",
        f"Role: {_as_text(_prose_value(entry, 'role', prose))}",
    ]
    invariants = _prose_list(entry, "invariants", prose)
    if invariants:
        lines.append("Invariants:")
        lines.extend(f"- {item}" for item in invariants)
    owner = entry.get("owner", "")
    lines.append(f"Owner: {owner if isinstance(owner, str) else ''}")
    return "\n".join(lines)


def _rule_block(
    name: str, quando: str, prescribes: list[str], text: str, show_headers: bool
) -> str:
    body = text.strip()
    if not show_headers:
        return f"### Rule {name}\n{body}"
    listed = ", ".join(prescribes)
    return (
        f"### Rule {name}\n"
        f"Name: {name}\n"
        f"When: {quando}\n"
        f"Prescribes: {listed}\n"
        f"Text:\n{body}"
    )


def _renamed_glossary(
    concepts: dict[str, dict[str, Any]],
    rename: tuple[tuple[str, str], ...],
) -> dict[str, dict[str, Any]]:
    if not rename:
        return concepts
    renamed: dict[str, dict[str, Any]] = {}
    for name, entry in concepts.items():
        new_name = alpha_rename(name, rename)
        if new_name in renamed:
            continue
        copy = dict(entry)
        for field in _PROSE_FIELDS:
            if isinstance(copy.get(field), str):
                copy[field] = alpha_rename(copy[field], rename)
        for field in _LIST_FIELDS:
            values = copy.get(field)
            if isinstance(values, list):
                copy[field] = [alpha_rename(str(item), rename) for item in values]
            elif isinstance(values, str):
                copy[field] = alpha_rename(values, rename)
        renamed[new_name] = copy
    return renamed


def _prose_value(entry: Mapping[str, Any], field: str, prose: str) -> Any:
    if prose == "en":
        english = entry.get(f"{field}_en")
        if isinstance(english, str) and english.strip():
            return english
        if isinstance(english, list) and english:
            return english
    return entry.get(field, "")


def _prose_list(entry: Mapping[str, Any], field: str, prose: str) -> list[str]:
    raw = _prose_value(entry, field, prose)
    if isinstance(raw, str):
        raw = [raw] if raw.strip() else []
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()]


def _prose_for_mentions(entry: Mapping[str, Any], prose: str) -> str:
    parts = [
        _as_text(_prose_value(entry, "definition", prose)),
        _as_text(_prose_value(entry, "role", prose)),
        " ".join(_prose_list(entry, "invariants", prose)),
    ]
    return "\n".join(parts)


def _mentions(text: str, names: list[str]) -> list[str]:
    if not text or not names:
        return []
    ordered = sorted(set(names), key=len, reverse=True)
    pattern = re.compile(
        "|".join(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])" for name in ordered)
    )
    found: list[str] = []
    seen: set[str] = set()
    for match in pattern.finditer(text):
        name = match.group(0)
        if name not in seen:
            seen.add(name)
            found.append(name)
    return found


def _rule_pairs(behaviors: Mapping[str, Any] | None) -> list[tuple[str, str]]:
    if not isinstance(behaviors, dict):
        return []
    pairs: list[tuple[str, str]] = []
    for key, value in behaviors.items():
        if not isinstance(key, str):
            continue
        if isinstance(value, str):
            pairs.append((key, value))
        elif isinstance(value, dict):
            text = value.get("Texto", value.get("text", ""))
            if text is None:
                rendered = ""
            elif isinstance(text, str):
                rendered = text
            else:
                rendered = str(text)
            pairs.append((key, rendered))
        elif value is None:
            continue
        else:
            pairs.append((key, str(value)))
    return pairs


def _coerce_glossary(raw: Any) -> dict[str, dict[str, Any]]:
    if isinstance(raw, dict):
        return {str(key): value for key, value in raw.items() if isinstance(value, dict)}
    if isinstance(raw, list):
        out: dict[str, dict[str, Any]] = {}
        for item in raw:
            if not isinstance(item, dict):
                continue
            name = item.get("concept") or item.get("Nome") or item.get("name")
            if isinstance(name, str) and name and name not in out:
                out[name] = item
        return out
    return {}


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return ""
    return str(value).strip()
