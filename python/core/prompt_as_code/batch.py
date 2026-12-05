"""Group cache misses into analysis calls. The cache key stays per unit.

A unit's key is computed before any grouping and does not include the other
units in the call. A batch is only transport for misses.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Mapping, Sequence

_ID = re.compile(r"^u(\d+)$")


def batch_limits() -> tuple[int, int]:
    """Max units and max estimated input tokens in one call.

    PROMPT_AS_CODE_BATCH_MAX_UNITS (default 8)
    PROMPT_AS_CODE_BATCH_MAX_INPUT_TOKENS (default 12000)
    """
    return _positive("PROMPT_AS_CODE_BATCH_MAX_UNITS", 8), _positive(
        "PROMPT_AS_CODE_BATCH_MAX_INPUT_TOKENS", 12000
    )


def _positive(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(1, int(raw))
    except ValueError:
        return default


def estimate_tokens(text: str) -> int:
    """Rough input size used only to cap a batch. Not a billable count."""
    return max(1, len(text) // 4)


def group_misses(kind: str, items: Sequence[tuple]) -> list[list[tuple]]:
    """Group misses, then cut each group on the configured caps.

    `items` are (unit, key, single_prompt). Entailment groups by concept, so
    every invariant of one concept shares the owner rule text until the cap
    splits them. Rule and read-vs-prescribe misses stay in plan order.
    The cap is measured on the shared prompt, not on copies of the single prompt.
    """
    if kind == "invariant_entailment":
        grouped: dict[tuple, list[tuple]] = {}
        order: list[tuple] = []
        for item in items:
            unit = item[0]
            concept = str(unit.material.get("concept") or "")
            rules = tuple(
                str(rule.get("rule") or "")
                for rule in (unit.material.get("rules") or [])
                if isinstance(rule, Mapping)
            )
            key = (concept, rules)
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            grouped[key].append(item)
        batches: list[list[tuple]] = []
        for key in order:
            batches.extend(chunk(kind, grouped[key]))
        return batches
    return chunk(kind, items)


def chunk(kind: str, items: Sequence[tuple]) -> list[list[tuple]]:
    max_units, max_tokens = batch_limits()
    batches: list[list[tuple]] = []
    current: list[tuple] = []
    for item in items:
        trial = current + [item]
        over = len(trial) > max_units or (
            bool(current) and estimate_tokens(batch_prompt(kind, _numbered(trial))) > max_tokens
        )
        if over:
            batches.append(current)
            current = [item]
        else:
            current = trial
    if current:
        batches.append(current)
    return batches


def _numbered(items: Sequence[tuple]) -> list[tuple[str, tuple]]:
    return [(f"u{index + 1}", item) for index, item in enumerate(items)]


def batch_prompt(kind: str, numbered: Sequence[tuple[str, tuple]]) -> str:
    """One prompt. Shared instructions and shared rule text are written once.

    Each unit has a stable id. The cache key is not part of this text.
    """
    if kind == "invariant_entailment":
        body = _entailment_body(numbered)
        shape = (
            '{"units": [{"id": "u1", "guaranteed": false, "rule": "", '
            '"invariant": "the invariant for that id", "sentence": "", "sentences": []}]}'
        )
    elif kind == "read_vs_prescribe":
        body = _read_body(numbered)
        shape = (
            '{"units": [{"id": "u1", "writes": [{"sentence": "verbatim sentence from that unit", '
            '"writes": "what that sentence writes"}]}]}'
        )
    else:
        body = _rule_body(numbered)
        shape = (
            '{"units": [{"id": "u1", "findings": [{"rule": "that unit\'s rule", '
            '"concept": "concept name", "invariant": "verbatim invariant", '
            '"sentence": "verbatim sentence", "explanation": "one short sentence", '
            '"severity": "warning"}]}]}'
        )
    return (
        "You answer several analysis units in one reply.\n"
        f"Analysis: {kind}\n"
        "Return one JSON object and nothing else. Every id below appears once. "
        "Do not invent a verdict for an id you skip.\n"
        f"{shape}\n\n"
        + body
    )


def _rule_body(numbered: Sequence[tuple[str, tuple]]) -> str:
    blocks = [
        "For each unit, report a sentence from that unit's Text or When only when it "
        "contradicts or weakens one of that unit's invariants. Copy both exactly. "
        "If nothing does, findings is []."
    ]
    for unit_id, item in numbered:
        unit = item[0]
        material = unit.material
        lines = [
            f"### {unit_id}",
            f"Rule: {unit.rule}",
            f"When: {material.get('when') or 'always'}",
            "Text:",
            str(material.get("text") or ""),
            "Invariants:",
        ]
        glossary = material.get("glossary") or {}
        if isinstance(glossary, Mapping):
            for name, entry in glossary.items():
                lines.append(f"Concept {name}")
                bullets = entry.get("invariants") if isinstance(entry, Mapping) else []
                for bullet in bullets or []:
                    lines.append(f"- {bullet}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def _read_body(numbered: Sequence[tuple[str, tuple]]) -> str:
    from .llm_check import _coverage_glossary_text, _coverage_owned_text

    glossary = "(none)"
    if numbered:
        glossary = _coverage_glossary_text(numbered[0][1][0].material.get("glossary"))
    blocks = [
        "A sentence writes when following it changes some state of the world after the turn. "
        "For each unit, which sentences, if followed, change some state after the turn that "
        "the unit's owned concepts do not cover? "
        "Copy each sentence exactly from that unit's When or Text. "
        "Name what it writes: a concept from the glossary if one fits, otherwise the object or state in the rule's words. "
        "If none, writes is [].",
        "Glossary:",
        glossary,
    ]
    for unit_id, item in numbered:
        unit = item[0]
        material = unit.material
        blocks.append(
            "\n".join([
                f"### {unit_id}",
                f"Rule: {unit.rule}",
                f"When: {material.get('when') or 'always'}",
                "Text:",
                str(material.get("text") or ""),
                "Owned concepts:",
                _coverage_owned_text(material.get("owned")),
            ])
        )
    return "\n\n".join(blocks)


def _entailment_body(numbered: Sequence[tuple[str, tuple]]) -> str:
    first = numbered[0][1][0]
    material = first.material
    rules = []
    for rule in material.get("rules") or []:
        if not isinstance(rule, Mapping):
            continue
        rules.append(
            f"Rule: {rule.get('rule')}\nWhen: {rule.get('when') or 'always'}\nText:\n{rule.get('text') or ''}"
        )
    owners = "yes" if material.get("owned") else "no"
    lines = [
        "You check whether the rule text guarantees each invariant. "
        "The When and Text together guarantee an invariant when they imply it. "
        "Copy the invariant exactly. Support a guarantee with one or more verbatim sentences from When or Text. "
        "guaranteed is true only when the text implies the invariant and every quote appears exactly in When or Text.",
        f"Concept: {material.get('concept') or ''}",
        f"Owned by a rule: {owners}",
        "Rules:",
        "\n\n".join(rules) or "(none)",
        "Invariants:",
    ]
    for unit_id, item in numbered:
        lines.append(f"### {unit_id}")
        lines.append(str(item[0].material.get("invariant") or ""))
    return "\n".join(lines)


def parse_batch(reply: str) -> dict[str, dict[str, Any]]:
    """Map id to its object. A missing or non-object id is simply absent."""
    from core.llm.json_extract import parse_json_object

    parsed = parse_json_object(reply or "")
    rows = parsed.get("units") if isinstance(parsed, dict) else None
    found: dict[str, dict[str, Any]] = {}
    if not isinstance(rows, list):
        return found
    for row in rows:
        if not isinstance(row, dict):
            continue
        unit_id = row.get("id")
        if not isinstance(unit_id, str) or not _ID.match(unit_id):
            continue
        if unit_id in found:
            continue
        found[unit_id] = row
    return found


def verdict_ok(kind: str, obj: Any) -> bool:
    """The object has the shape that unit's filter already understands.

    An empty findings list is a real verdict. A missing field is not.
    """
    if not isinstance(obj, dict):
        return False
    if kind == "rule":
        return isinstance(obj.get("findings"), list)
    if kind == "read_vs_prescribe":
        return isinstance(obj.get("writes"), list)
    if kind == "invariant_entailment":
        has_quote = isinstance(obj.get("sentence"), str) or isinstance(obj.get("sentences"), list)
        return isinstance(obj.get("guaranteed"), bool) and has_quote
    return False


def unit_reply(obj: Mapping[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False)
