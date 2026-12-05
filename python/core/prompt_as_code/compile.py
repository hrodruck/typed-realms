"""Compile a room's base text into one deterministic program string.

The program depends on behaviors, glossary, contracts, compile mode, and config.
It does not depend on the grid, objects, or the command. Callers cache it and
place it in the prompt before that per-turn state.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import replace
from typing import Any, Mapping

from .config import PromptAsCodeConfig

# The only guards the compiler decides. Anything else, including a sentence
# about tick or turn, is prose and stays. `always` only hides the When line.
_ALWAYS = {"", "always"}
_NEVER = {"never"}

_PROSE_FIELDS = ("definition", "role", "definition_en", "role_en")
_LIST_FIELDS = ("invariants", "invariants_en")

_TERMS_HEADER = "### Terms"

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
    parts = re.split(r'("(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')', text)
    renamed: list[str] = []
    for index, part in enumerate(parts):
        if index % 2 == 1:
            renamed.append(part)
            continue
        for source, target in ordered:
            part = re.sub(
                rf"(?<![A-Za-z0-9_]){re.escape(source)}(?![A-Za-z0-9_])",
                lambda _match, replacement=target: replacement,
                part,
            )
        renamed.append(part)
    return "".join(renamed)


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
    rename = _merged_renames(concepts, mode, config.rename)
    config = replace(config, rename=rename)
    if not concepts and not contract_map:
        return _plain_program(rules, config.rename)

    kept = _kept_rules(rules, contract_map, mode=mode, config=config)
    # Concepts and invariants stay in the level. They drive scope resolution
    # and the checker. The prompt receives only the normalized rules.
    blocks: list[str] = []
    for name, quando, _prescribes, text in kept:
        blocks.append(_rule_block(name, quando, text, config.show_headers))
    if not blocks:
        blocks.append("(no rules)")
    return "\n\n".join(blocks) + "\n"


def _merged_renames(
    concepts: Mapping[str, Any],
    mode: str,
    explicit: tuple[tuple[str, str], ...],
) -> tuple[tuple[str, str], ...]:
    """Glossary scope resolutions, then explicit pairs. A later pair wins on the same term.

    `mode` is only the key of this compile pass. The term and its replacement
    both come from that concept's `scoped` object. A target equal to the term
    is identity and is not applied.
    """
    chosen: dict[str, str] = {}
    for entry in concepts.values():
        if not isinstance(entry, dict):
            continue
        scoped = entry.get("scoped")
        if not isinstance(scoped, dict):
            continue
        term = scoped.get("term")
        target = scoped.get(mode)
        if isinstance(term, str) and term and isinstance(target, str) and target and target != term:
            chosen[term] = target
        # Each form maps a compile pass to the exact word used in that pass.
        # No stemming: "turns" is a declared word, not a computed plural of "turn".
        forms = scoped.get("forms")
        if isinstance(forms, list):
            for form in forms:
                if not isinstance(form, dict):
                    continue
                surface = form.get(mode)
                if not isinstance(surface, str) or not surface:
                    continue
                for pass_name, word in form.items():
                    if pass_name == mode or not isinstance(word, str) or not word or word == surface:
                        continue
                    chosen[word] = surface
    for source, target in explicit:
        if source:
            chosen[source] = target
    return tuple(chosen.items())


def static_guard_phrases() -> frozenset[str]:
    """The two guards the compiler decides. Empty When is the same as always."""
    return frozenset({"always", "never"})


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


def guard_is_static_false(quando: str, *, mode: str = "turn") -> bool:
    """True only when When is the word never. The compile pass does not matter."""
    del mode
    key = " ".join((quando or "").strip().lower().split())
    return key in _NEVER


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
    """Read When and Prescribes from one contract. This note is not prompt text.

    Prescribes names the concepts whose invariants this rule is responsible for.
    It does not make the rule the only writer: other rules may change that state
    as long as they do not contradict the invariants. The turn prompt never
    receives Prescribes, concepts, or invariants.
    """
    if not isinstance(raw, dict):
        return "always", []
    quando = raw.get("When", raw.get("when", "always"))
    if not isinstance(quando, str) or not quando.strip():
        quando = "always"
    prescribes = raw.get("Prescribes", raw.get("prescribes", []))
    return quando.strip(), _prescribes(prescribes)


def _prescribes(raw: Any) -> list[str]:
    """Names listed under Prescribes. Not copied into the turn prompt.

    Prescribes names the concepts whose invariants this rule is responsible for.
    It does not make the rule the only writer: other rules may change that state
    as long as they do not contradict the invariants.
    """
    if isinstance(raw, str):
        parts = [part.strip() for part in raw.split(",")]
        return [part for part in parts if part]
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    return []


def _is_always(quando: str) -> bool:
    return " ".join((quando or "").strip().lower().split()) in _ALWAYS


def _terms_block(concepts: Mapping[str, dict[str, Any]], prose: str) -> str:
    lines = [_TERMS_HEADER]
    for name, entry in concepts.items():
        definition = _as_text(_prose_value(entry, "definition", prose))
        lines.append(f"- {name}: {definition}")
        for item in _prose_list(entry, "invariants", prose):
            lines.append(f"  - {item}")
    return "\n".join(lines)


def _rule_block(name: str, quando: str, text: str, show_headers: bool) -> str:
    lines = [f"### Rule {name}"]
    if show_headers and not _is_always(quando):
        lines.append(f"When: {quando}")
    lines.append(text.strip())
    return "\n".join(lines)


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


def program_sha256(
    behaviors: Mapping[str, Any],
    glossary: Mapping[str, Any] | None,
    contracts: Mapping[str, Any] | None,
) -> str:
    """Hash of the normalized turn program. Independent of the grid and the command."""
    text = compile_program(behaviors, glossary, contracts, mode="turn")
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def glossary_sha256(glossary: Mapping[str, Any] | None) -> str:
    payload = json.dumps(glossary if isinstance(glossary, dict) else {}, sort_keys=True, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _as_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if value is None:
        return ""
    return str(value).strip()
