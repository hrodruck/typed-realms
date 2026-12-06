"""One wording for the analysis prompts, shared by the single and the batch call.

A cache key names a unit, not the call that answered it. A unit can be asked alone
or inside a batch, so both calls must say the same thing about the task. The
instructions, the blocks of material and the context header live here once. Single
and batch only add their own reply shape and, for a batch, the unit ids.
The cache key hashes the rendered prompt (see `template_digest` in llm_check), so
editing any wording here changes the key.
"""

from __future__ import annotations

from typing import Any, Mapping

RULE_INSTRUCTIONS = (
    "You analyze a rule of a natural-language game program at compile time.\n"
    "You do not rewrite the rule. You do not invent sentences or invariants.\n"
    "Report a sentence from the rule's Text or When only when that sentence contradicts "
    "or weakens one of the invariants listed for that rule.\n"
    "Copy invariant and sentence exactly from the material.\n"
    'severity is "warning" or "error".\n'
    "If nothing contradicts or weakens an invariant, findings is []."
)

RULE_FINDING = (
    '{"rule": "the rule name", "concept": "concept name", '
    '"invariant": "verbatim invariant bullet", "sentence": "verbatim sentence from Text or When", '
    '"explanation": "one short sentence", "severity": "warning"}'
)
RULE_SHAPE = '{"findings": [' + RULE_FINDING + "]}"

ENTAILMENT_INSTRUCTIONS = (
    "You check whether rule text guarantees an invariant of a concept.\n"
    "You do not rewrite the rules. You do not invent sentences or invariants.\n"
    "The When and Text together guarantee an invariant when they imply it, even if no "
    "sentence is a copy of the invariant.\n"
    "Copy the invariant exactly. Support a guarantee with one or more verbatim sentences "
    "copied from When or Text.\n"
    "guaranteed is true only when the rule text implies the invariant and every supporting "
    "sentence is copied exactly from When or Text.\n"
    "Put one contiguous quote in sentence. Put any further quotes in sentences.\n"
    "If the text does not imply the invariant, or you have no verbatim support, guaranteed "
    "is false and rule, sentence and sentences are empty."
)

ENTAILMENT_SHAPE = (
    '{"guaranteed": true, "rule": "rule name", "invariant": "the invariant", '
    '"sentence": "one verbatim sentence from When or Text", '
    '"sentences": ["another verbatim sentence from When or Text"]}'
)

CONTEXT_HEADER = (
    "Context rules. They own concepts the invariant names. Use them to read the "
    "invariant. Quote support only from the Rules above, never from these."
)

# What is added around one unit's material by each way of asking.
SINGLE_REPLY = "Reply with one JSON object and nothing else, in this shape:\n"
BATCH_HEAD = (
    "You answer several analysis units in one reply.\n"
    "Return one JSON object and nothing else. Every id below appears once. "
    "Do not invent a verdict for an id you skip.\n"
)
BATCH_RULE_SHAPE = '{"units": [{"id": "u1", "findings": [' + RULE_FINDING + "]}]}"
BATCH_ENTAILMENT_SHAPE = (
    '{"units": [{"id": "u1", "guaranteed": false, "rule": "", '
    '"invariant": "the invariant for that id", "sentence": "", "sentences": []}]}'
)


def concept_lines(glossary: Mapping[str, Any]) -> list[str]:
    lines: list[str] = []
    for name, entry in glossary.items():
        lines.append(f"Concept {name}")
        bullets = entry.get("invariants") if isinstance(entry, Mapping) else []
        for bullet in bullets or []:
            lines.append(f"- {bullet}")
    return lines


def rule_unit_block(rule: str, material: Mapping[str, Any]) -> str:
    """The rule, its When and Text, and the invariants it is checked against."""
    glossary = material.get("glossary") or {}
    lines = [
        f"Rule: {rule}",
        f"When: {material.get('when') or 'always'}",
        "Text:",
        str(material.get("text") or ""),
        "",
        "Invariants:",
        *(concept_lines(glossary) if isinstance(glossary, Mapping) else []),
    ]
    if not (isinstance(glossary, Mapping) and glossary):
        lines.append("(none)")
    return "\n".join(lines)


def rule_text_block(item: Mapping[str, Any]) -> str:
    return f"Rule: {item.get('rule')}\nWhen: {item.get('when') or 'always'}\nText:\n{item.get('text') or ''}"


def owners_text(material: Mapping[str, Any]) -> str:
    if not material.get("owned"):
        return "none"
    return ", ".join(str(item.get("rule")) for item in (material.get("rules") or []))


def related_block(material: Mapping[str, Any]) -> str:
    """Rules that own concepts the invariant names. Read them for meaning, never as support."""
    items = [item for item in (material.get("related") or []) if isinstance(item, Mapping)]
    if not items:
        return ""
    blocks = [CONTEXT_HEADER]
    for item in items:
        blocks.append(
            f"Rule: {item.get('rule')} (owns {item.get('concept')})\n"
            f"When: {item.get('when') or 'always'}\nText:\n{item.get('text') or ''}"
        )
    return "\n\n".join(blocks)


def entailment_material(material: Mapping[str, Any]) -> str:
    """Concept, owners and rules of one invariant's unit. Same text single or batched."""
    rules = [
        rule_text_block(item) for item in (material.get("rules") or []) if isinstance(item, Mapping)
    ]
    context = related_block(material)
    if context:
        rules.append(context)
    return (
        f"Concept: {material.get('concept') or ''}\n"
        f"Owned by: {owners_text(material)}\n\n"
        "Rules:\n" + "\n\n".join(rules or ["(no rules)"])
    )
