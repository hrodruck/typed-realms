"""Group cache misses into analysis calls. The cache key stays per unit.

A unit's key is computed before any grouping and does not include the other
units in the call. A batch is only transport for misses.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any, Mapping, Sequence

from . import prompts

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
    splits them. Rule misses stay in plan order.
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
            related = tuple(
                str(rule.get("rule") or "")
                for rule in (unit.material.get("related") or [])
                if isinstance(rule, Mapping)
            )
            key = (concept, rules, related)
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
        shape = prompts.BATCH_ENTAILMENT_SHAPE
    else:
        body = _rule_body(numbered)
        shape = prompts.BATCH_RULE_SHAPE
    return f"{prompts.BATCH_HEAD}Analysis: {kind}\n{shape}\n\n" + body


def _rule_body(numbered: Sequence[tuple[str, tuple]]) -> str:
    blocks = [prompts.RULE_INSTRUCTIONS]
    for unit_id, item in numbered:
        unit = item[0]
        blocks.append(f"### {unit_id}\n" + prompts.rule_unit_block(unit.rule, unit.material))
    return "\n\n".join(blocks)


def _entailment_body(numbered: Sequence[tuple[str, tuple]]) -> str:
    material = numbered[0][1][0].material
    lines = [
        prompts.ENTAILMENT_INSTRUCTIONS,
        "",
        prompts.entailment_material(material),
        "",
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
    if kind == "invariant_entailment":
        has_quote = isinstance(obj.get("sentence"), str) or isinstance(obj.get("sentences"), list)
        return isinstance(obj.get("guaranteed"), bool) and has_quote
    return False


def unit_reply(obj: Mapping[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False)
