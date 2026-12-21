"""Generic compile, lint, and fix prompts. No scene-specific examples."""

from __future__ import annotations

PASS1_PROMPT = """You compile a text-simulation scene's free-text Behaviors into a Behavior DAG.

Return ONLY one compact JSON object (no markdown fences, no commentary) with this exact shape:
{{"rules":{{"<RuleKey>":{{"header":"<short When summary>","always_on":true|false,"reads":["<state facet>"],"writes":["<state facet>"]}}}},"causal_edges":[{{"from":"<RuleKey>","to":"<RuleKey>","why":"<same-turn causal trigger>"}}]}}

Guidelines:
- Include EVERY original rule key exactly as given. Do not invent or omit keys.
- header: concise 6-14 word summary of WHEN this rule applies (not a paraphrase of the whole rule).
- always_on: true only if the rule must be evaluated on virtually every turn (core turn structure, movement, physics, validity, view rendering, RNG, routing, general precedence); false if it applies only to specific actions, domains, objects, or states.
- reads / writes: concise free-form natural-language state facets. Keep lists tight (only real state reads/mutations).
- causal_edges: SAME-TURN causal triggers ONLY (RuleA firing directly causes RuleB to need to run in the same turn). Do NOT add an edge merely because RuleB reads state that RuleA can write.
- Keep JSON compact (single-line or minimal whitespace) so output stays concise.

Pinned always_on keys present in this scene: {pinned}

Scene objects:
{objects}

Behaviors:
{behaviors}
"""

PASS2A_PROMPT = """You are a strict semantic linter for a text-simulation scene's free-text Behaviors.
Your job is to find ONLY two classes of defects:

1. "multi_writer": Two or more rules mutate the SAME conceptual state, object property, flag, counter, or world invariant — judge strictly by SEMANTIC MEANING, NEVER by exact string matching. Two rules can phrase the same state differently and still be a multi_writer conflict (single-writer / single-source-of-truth violation).
2. "dead_rule": A rule whose governed objects, entities, mechanics, or situations do NOT exist in this scene and cannot occur here (unreachable or leftover from another template/scene). Do NOT flag core generic engine rules (movement, combat, inventory, view, RNG, etc.) as dead unless they specifically govern something impossible in this scene.

Return ONLY one compact JSON object (no markdown fences, no commentary):
{{"semantic_warnings":[{{"kind":"multi_writer"|"dead_rule","severity":"high"|"medium"|"low","rules":["<RuleKey>",...],"facet_or_topic":"<short conceptual state or topic>","detail":"<concise explanation>","suggested_fix":"<concrete minimal edit: which rule owns the write or which rule to remove/trim, without introducing back-references>"}}]}}

Rules:
- Only use exact rule keys present in Behaviors.
- Be thorough and precise: cross-check both the raw prose Behaviors AND the extracted reads/writes facets below.
- Do not invent trivial or speculative warnings. Every warning must point to a real conflict or truly dead rule.
- Keep suggested_fix concrete and clean (avoid telling a rule to name another rule in prose).

Scene objects:
{objects}

Extracted reads/writes from Pass 1:
{facets}

Raw Behaviors:
{behaviors}
"""

PASS2B_PROMPT = """You are a strict semantic architecture linter (Dijkstra structured decomposition + SOLID / Open-Closed Principle) for a text-simulation scene's free-text Behaviors.
Your job is to find ONLY two classes of defects:

1. "cycle_or_coupling":
   - Explicit prose cross-references / GOTO-like jumps naming another rule, or delegating by rule name.
   - Duplicated logic or contradictory conditions repeated across multiple rules.
   - Dependency cycles or ping-pong coupling between rules.
   - Scene-specific logic leaked into generic engine rules (routing, movement, view, or validity rules hardcoding scene-specific entities or events).
2. "mixed_responsibility":
   - A single rule mixing unrelated concerns (core simulation or win-loss logic mixed with UI/view formatting, or action validation mixed with turn cadence/narration).
   - Open-Closed Principle (OCP) violations: a generic mechanic hardcoding special-case exceptions for specific scene items/entities instead of exposing a clean rule/hook that specific rules extend.

Return ONLY one compact JSON object (no markdown fences, no commentary):
{{"semantic_warnings":[{{"kind":"cycle_or_coupling"|"mixed_responsibility","severity":"high"|"medium"|"low","rules":["<RuleKey>",...],"facet_or_topic":"<short topic>","detail":"<concise explanation>","suggested_fix":"<concrete minimal refactor preserving exact gameplay semantics, without adding rule-name cross-references>"}}]}}

Rules:
- Only use exact rule keys present in Behaviors.
- Cross-check both the raw prose Behaviors AND the Pass 1 causal_edges below.
- Do not duplicate multi-writer or dead-rule findings unless they are specifically a coupling/mixed-responsibility defect.
- Every warning must be actionable and concrete.

Scene objects:
{objects}

Pass 1 causal_edges:
{edges}

Raw Behaviors:
{behaviors}
"""

FIX_PROMPT = """You refactor a text-simulation scene's free-text Behaviors so they resolve ONLY the listed warnings.

Return ONLY one compact JSON object (no markdown fences, no commentary) with this exact shape:
{{"Behaviors":{{"<RuleKey>":"<full free-text rule>"}}}}

Guidelines:
- Output the COMPLETE Behaviors dict after the edits: every remaining rule, with its full free-text body.
- Preserve gameplay intent and the original natural-language authoring style.
- Keep every rule as free-text prose. Do not introduce enums, rigid variables, author-written event registries, or rule-name cross-references.
- You may edit a rule, split a mixed-responsibility rule into additional free-text rules, or delete a dead rule.
- Keep original rule keys unless a listed warning requires a split or a dead-rule deletion.
- New keys created by a split must be short identifiers: letters, digits, and underscores, starting with a letter.
- Resolve every listed warning. Do not add unrelated rules, commentary, or extra keys outside Behaviors.
- Do not rewrite rules that are unrelated to the listed warnings.

Warnings to resolve:
{warnings}

Scene objects:
{objects}

Current Behaviors:
{behaviors}
"""
