"""Compile-time semantic check. One strong model, never a per-turn call.

The model only points at sentences that contradict or weaken an invariant.
It does not rewrite the program. A finding is kept only when its sentence and
its invariant are verbatim substrings of the rule and the glossary.

Verdicts are one JSON file per analysis key, under PROMPT_AS_CODE_ANALYSIS_CACHE_DIR
(or python/.cache/prompt_as_code_analysis when that variable is unset). A process
keeps a memory index of those files. The deterministic compile cache stays in
memory and is not written here. A unit is a rule today. A future pairwise check
uses the same key function with kind "pair" and the two rule names, so a pair is
re-run only when that pair's material changes.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from core.llm.factory import create_llm_client, llm_key_env_for_provider
from core.llm.json_extract import parse_json_object
from core.llm.usage import LLMUsage

logger = logging.getLogger("core.prompt_as_code")

ANALYSIS_PROMPT_VERSION = "1"
READ_PRESCRIBE_VERSION = "1"
ENTAILMENT_VERSION = "1"

ANALYSIS_PROMPT = """You analyze one rule of a natural-language game program at compile time.
You do not rewrite the rule. You do not invent sentences or invariants.
Report a sentence from this rule's Text or When only when that sentence contradicts or weakens one of the invariants below.

Rule: {rule}
When: {when}
Text:
{text}

Invariants:
{invariants}

Reply with one JSON object and nothing else, in this shape:
{{"findings": [{{"rule": "{rule}", "concept": "concept name", "invariant": "verbatim invariant bullet", "sentence": "verbatim sentence from Text or When", "explanation": "one short sentence", "severity": "warning"}}]}}
severity is "warning" or "error".
Copy invariant and sentence exactly from the material above.
If nothing contradicts or weakens an invariant, return {{"findings": []}}.
"""

READ_PRESCRIBE_PROMPT = """You classify mentions in one rule of a natural-language game program.
You do not rewrite the rule. You do not invent names or sentences.
A prescription writes that concept or that object's state. A read only consults the name.
Classify every mention of a listed name in Text and When.

Rule: {rule}
When: {when}
Text:
{text}

Names:
{names}

Reply with one JSON object and nothing else:
{{"mentions": [{{"name": "one name from Names", "relation": "read", "sentence": "verbatim sentence from Text or When"}}]}}
relation is "read" or "prescription".
Copy name exactly from Names. Copy sentence exactly from Text or When.
If none of those names are mentioned, return {{"mentions": []}}.
"""

ENTAILMENT_PROMPT = """You check whether rule text guarantees one invariant of a concept.
You do not rewrite the rules. You do not invent sentences or invariants.
Copy the invariant exactly. If a sentence states it, copy that sentence exactly from When or Text.

Concept: {concept}
Invariant:
{invariant}
Owned by: {owners}

Rules:
{rules}

Reply with one JSON object and nothing else:
{{"guaranteed": true, "rule": "rule name", "invariant": "{invariant}", "sentence": "verbatim sentence from When or Text"}}
guaranteed is true only when one of those sentences states the invariant.
If nothing states it, return {{"guaranteed": false, "rule": "", "invariant": "{invariant}", "sentence": ""}}.
"""

# key -> filtered findings. Shared by the CLI and the background trigger.
_verdicts: dict[str, list["LlmFinding"]] = {}
# level name -> rule name -> findings from the last refresh of that level.
_by_level: dict[str, dict[str, list["LlmFinding"]]] = {}
_skip_logged = False


@dataclass(frozen=True)
class LlmFinding:
    rule: str
    concept: str
    invariant: str
    sentence: str
    explanation: str
    severity: str

    def __str__(self) -> str:
        return (
            f"{self.severity}: {self.rule}: {self.concept}: {self.explanation}\n"
            f"    sentence: {self.sentence}\n"
            f"    invariant: {self.invariant}"
        )


@dataclass(frozen=True)
class LlmRun:
    findings: list[LlmFinding]
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0
    cached: int = 0
    model: str = ""


@dataclass(frozen=True)
class AnalysisUnit:
    """One cacheable analysis. `kind` is "rule" today and "pair" for a later check."""

    kind: str
    identity: tuple[str, ...]
    material: dict[str, Any]

    @property
    def rule(self) -> str:
        return self.identity[0]


def default_model() -> str:
    """PROMPT_AS_CODE_LLM_MODEL. Does not read CELERIS_MODEL."""
    return os.getenv("PROMPT_AS_CODE_LLM_MODEL", "").strip() or "celeris-1-magnus"


def default_provider() -> str:
    """PROMPT_AS_CODE_LLM_PROVIDER. The analyses use the repo's Celeris client."""
    return os.getenv("PROMPT_AS_CODE_LLM_PROVIDER", "").strip() or "celeris"


def default_reasoning() -> str:
    """PROMPT_AS_CODE_LLM_REASONING. Does not read CELERIS_REASONING_EFFORT.

    Magnus accepts low, medium, or xhigh. Rodrigo asked for high, which Magnus
    rejects, so high and any other value are sent as xhigh.
    """
    raw = os.getenv("PROMPT_AS_CODE_LLM_REASONING", "").strip().lower()
    if raw in {"low", "medium", "xhigh"}:
        return raw
    return "xhigh"


def analysis_client():
    """Celeris client aimed at the analysis model, not the game-turn model or URL."""
    model = default_model()
    provider = default_provider()
    if provider == "celeris":
        from core.llm.celeris_client import CelerisClient, api_url_for_model

        return CelerisClient(api_url=api_url_for_model(model), default_model=model)
    return create_llm_client(provider, default_provider=provider)


def analysis_cache_dir() -> Path:
    """PROMPT_AS_CODE_ANALYSIS_CACHE_DIR, or a local directory the repo ignores.

    On Render the env var points at the persistent disk, for example
    /data/prompt_as_code_analysis. The deterministic compile cache is not stored here.
    """
    raw = os.getenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parents[2] / ".cache" / "prompt_as_code_analysis"


def client_configured() -> bool:
    env_name = llm_key_env_for_provider(default_provider())
    return bool(os.getenv(env_name, "").strip())


def analysis_key(
    kind: str,
    identity: tuple[str, ...],
    material: Mapping[str, Any],
    model: str,
    version: str | None = None,
) -> str:
    payload = {
        "version": version or ANALYSIS_PROMPT_VERSION,
        "kind": kind,
        "identity": identity,
        "material": material,
        "model": model,
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def pair_key(rule_a: str, rule_b: str, material: Mapping[str, Any], model: str) -> str:
    """Stable key for a future pairwise analysis. Order of the two names does not matter."""
    identity = tuple(sorted((rule_a, rule_b)))
    return analysis_key("pair", identity, material, model)


def clear_llm_cache() -> None:
    """Drop the in-process index. Files on disk stay and are read again."""
    _verdicts.clear()
    _by_level.clear()


def _lookup(key: str, directory: Path) -> list[LlmFinding] | None:
    if key in _verdicts:
        return list(_verdicts[key])
    loaded = _read_disk(key, directory)
    if loaded is None:
        return None
    _verdicts[key] = loaded
    return list(loaded)


def _store(key: str, findings: list[LlmFinding], directory: Path) -> None:
    _verdicts[key] = list(findings)
    _write_disk(key, findings, directory)


def _read_disk(key: str, directory: Path) -> list[LlmFinding] | None:
    path = directory / f"{key}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, list):
        return None
    findings: list[LlmFinding] = []
    for row in data:
        item = _finding_from(row)
        if item is None:
            return None
        findings.append(item)
    return findings


def _write_disk(key: str, findings: list[LlmFinding], directory: Path) -> None:
    """Write a temp file in the cache directory, then rename it over the real name."""
    try:
        directory.mkdir(parents=True, exist_ok=True)
        payload = [
            {
                "rule": item.rule,
                "concept": item.concept,
                "invariant": item.invariant,
                "sentence": item.sentence,
                "explanation": item.explanation,
                "severity": item.severity,
            }
            for item in findings
        ]
        fd, tmp_name = tempfile.mkstemp(prefix=f".{key}.", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, directory / f"{key}.json")
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except OSError:
        logger.exception("prompt-as-code llm check could not store %s", key)


def _finding_from(row: Any) -> LlmFinding | None:
    if not isinstance(row, dict):
        return None
    try:
        return LlmFinding(
            rule=str(row["rule"]),
            concept=str(row["concept"]),
            invariant=str(row["invariant"]),
            sentence=str(row["sentence"]),
            explanation=str(row["explanation"]),
            severity=str(row.get("severity") or "warning"),
        )
    except KeyError:
        return None


def latest_findings(level_name: str) -> list[LlmFinding]:
    by_rule = _by_level.get(level_name) or {}
    findings: list[LlmFinding] = []
    for items in by_rule.values():
        findings.extend(items)
    return findings


def plan_rule_units(level: Mapping[str, Any], model: str) -> list[tuple[AnalysisUnit, str]]:
    """Each rule that touches an invariant, with the key of its current material."""
    behaviors = _dict(level.get("Behaviors", level.get("behaviors")))
    glossary = _dict(level.get("Glossary", level.get("glossary")))
    contracts = _dict(level.get("RuleContracts", level.get("rule_contracts")))
    planned: list[tuple[AnalysisUnit, str]] = []
    for rule, raw in behaviors.items():
        if not isinstance(raw, str):
            continue
        contract = contracts.get(rule) if isinstance(contracts.get(rule), dict) else {}
        when = _when(contract)
        relevant = _relevant(when, raw, contract, glossary)
        if not relevant:
            continue
        material = {"when": when, "text": raw, "glossary": relevant}
        unit = AnalysisUnit("rule", (str(rule),), material)
        planned.append((unit, analysis_key("rule", unit.identity, material, model)))
    return planned


def plan_read_units(level: Mapping[str, Any], model: str) -> list[tuple[AnalysisUnit, str]]:
    """Each rule that mentions a concept or object, keyed without asking the model who owns it."""
    from .check import object_writers

    behaviors = _dict(level.get("Behaviors", level.get("behaviors")))
    glossary = _dict(level.get("Glossary", level.get("glossary")))
    contracts = _dict(level.get("RuleContracts", level.get("rule_contracts")))
    objects = list(_dict(level.get("Objects", level.get("objects"))))
    writers = object_writers(level)
    planned: list[tuple[AnalysisUnit, str]] = []
    for rule, raw in behaviors.items():
        if not isinstance(raw, str):
            continue
        contract = contracts.get(rule) if isinstance(contracts.get(rule), dict) else {}
        when = _when(contract)
        names = _mentioned_names(when, raw, list(glossary), objects)
        if not names:
            continue
        owned: list[str] = []
        for name in _prescribes(contract):
            if name not in owned:
                owned.append(name)
        for obj, rules in writers.items():
            if str(rule) in rules and obj not in owned:
                owned.append(obj)
        material = {"when": when, "text": raw, "names": names, "owned": owned}
        unit = AnalysisUnit("read_vs_prescribe", (str(rule),), material)
        planned.append((
            unit,
            analysis_key(
                "read_vs_prescribe", unit.identity, material, model, version=READ_PRESCRIBE_VERSION
            ),
        ))
    return planned


def plan_entailment_units(level: Mapping[str, Any], model: str) -> list[tuple[AnalysisUnit, str]]:
    """One unit per invariant. The key is that invariant plus the rule text the model sees."""
    behaviors = _dict(level.get("Behaviors", level.get("behaviors")))
    glossary = _dict(level.get("Glossary", level.get("glossary")))
    contracts = _dict(level.get("RuleContracts", level.get("rule_contracts")))
    owners: dict[str, list[str]] = {}
    for rule, raw in behaviors.items():
        if not isinstance(raw, str):
            continue
        contract = contracts.get(rule) if isinstance(contracts.get(rule), dict) else {}
        for name in _prescribes(contract):
            if name in glossary:
                owners.setdefault(name, []).append(str(rule))
    planned: list[tuple[AnalysisUnit, str]] = []
    for concept, entry in glossary.items():
        if not isinstance(entry, dict):
            continue
        bullets = _invariants(entry)
        if not bullets:
            continue
        owner_rules = owners.get(str(concept), [])
        shown = owner_rules or [str(rule) for rule, raw in behaviors.items() if isinstance(raw, str)]
        rules_material = []
        for rule in shown:
            contract = contracts.get(rule) if isinstance(contracts.get(rule), dict) else {}
            text = behaviors.get(rule)
            rules_material.append({
                "rule": rule,
                "when": _when(contract),
                "text": text if isinstance(text, str) else "",
            })
        for invariant in bullets:
            material = {
                "concept": str(concept),
                "invariant": invariant,
                "owned": bool(owner_rules),
                "rules": rules_material,
            }
            unit = AnalysisUnit("invariant_entailment", (str(concept),), material)
            planned.append((
                unit,
                analysis_key(
                    "invariant_entailment",
                    (str(concept), invariant),
                    material,
                    model,
                    version=ENTAILMENT_VERSION,
                ),
            ))
    return planned


async def refresh_level(
    level_name: str,
    level: Mapping[str, Any],
    client: Any,
    *,
    model: str | None = None,
    reasoning: str | None = None,
    directory: Path | None = None,
) -> LlmRun:
    """Re-analyze only rules whose key is not already cached. Never writes the program."""
    model = model or default_model()
    reasoning = reasoning or default_reasoning()
    directory = directory if directory is not None else analysis_cache_dir()
    passes = (
        (plan_rule_units(level, model), _prompt, _filter, False),
        (plan_read_units(level, model), _read_prompt, _filter_mentions, True),
        (plan_entailment_units(level, model), _entailment_prompt, _filter_entailment, False),
    )
    calls = 0
    cached = 0
    input_tokens = 0
    output_tokens = 0
    by_rule: dict[str, list[LlmFinding]] = {}
    for planned, prompter, accept, report_ownership in passes:
        for unit, key in planned:
            stored = _lookup(key, directory)
            if stored is None:
                prompt = prompter(unit.rule, unit.material)
                text, usage = await _complete(client, prompt, model, reasoning)
                calls += 1
                if usage is not None:
                    input_tokens += usage.input_tokens
                    output_tokens += usage.output_tokens
                stored = accept(unit.rule, unit.material, text)
                _store(key, stored, directory)
                _log_analysis(
                    "llm_call", level_name, unit.kind, unit.rule, key, model,
                    prompt=prompt, response=text, usage=usage,
                )
            else:
                cached += 1
                _log_analysis("cache_hit", level_name, unit.kind, unit.rule, key, model)
            exposed = _ownership_report(unit.rule, stored, unit.material) if report_ownership else stored
            by_rule.setdefault(unit.rule, []).extend(exposed)
    _by_level[level_name] = by_rule
    findings = [item for items in by_rule.values() for item in items]
    from .log import write_findings

    write_findings(
        level_name,
        [
            {
                "rule": item.rule,
                "concept": item.concept,
                "invariant": item.invariant,
                "sentence": item.sentence,
                "explanation": item.explanation,
                "severity": item.severity,
            }
            for item in findings
        ],
        analysis=True,
    )
    if calls:
        logger.info(
            "prompt-as-code llm check %s: %d findings, %d calls, %d cached, model=%s",
            level_name, len(findings), calls, cached, model,
        )
        for item in findings:
            logger.info("prompt-as-code llm finding %s", item)
    return LlmRun(
        findings=findings,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        calls=calls,
        cached=cached,
        model=model,
    )


def schedule_level_analysis(
    level_name: str,
    level: Mapping[str, Any],
    client: Any = None,
) -> None:
    """Start a refresh if any rule key is stale. Returns immediately. Never raises."""
    try:
        if client is None and not client_configured():
            _log_skip_once()
            return
        snapshot = json.loads(json.dumps(level, default=str))
        model = default_model()
        directory = analysis_cache_dir()
        planned = (
            plan_rule_units(snapshot, model)
            + plan_read_units(snapshot, model)
            + plan_entailment_units(snapshot, model)
        )
        stale = [key for _unit, key in planned if _lookup(key, directory) is None]
        if not stale:
            return

        async def run() -> None:
            active = client if client is not None else analysis_client()
            try:
                await refresh_level(level_name, snapshot, active, model=model)
            except Exception:
                logger.exception("prompt-as-code llm check failed for %s", level_name)
            finally:
                if client is None:
                    close = getattr(active, "close", None)
                    if close is not None:
                        await close()

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            loop.create_task(run())
            return
        threading.Thread(target=lambda: asyncio.run(run()), name="prompt-as-code-llm", daemon=True).start()
    except Exception:
        logger.exception("prompt-as-code llm check could not be scheduled")


async def analyze_paths(paths: Sequence[str]) -> LlmRun:
    """CLI entry. Incremental, same cache as the background trigger. Waits, because this is not a turn."""
    if not client_configured():
        _log_skip_once()
        return LlmRun(findings=[], model=default_model())
    client = analysis_client()
    try:
        combined: list[LlmFinding] = []
        totals = LlmRun(findings=[])
        for raw in paths:
            from pathlib import Path

            data = json.loads(Path(raw).read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
            run = await refresh_level(Path(raw).stem, data, client)
            combined.extend(run.findings)
            totals = LlmRun(
                findings=combined,
                input_tokens=totals.input_tokens + run.input_tokens,
                output_tokens=totals.output_tokens + run.output_tokens,
                calls=totals.calls + run.calls,
                cached=totals.cached + run.cached,
                model=run.model,
            )
        return totals
    finally:
        close = getattr(client, "close", None)
        if close is not None:
            await close()


def _entailment_prompt(rule: str, material: Mapping[str, Any]) -> str:
    del rule
    blocks: list[str] = []
    for item in material.get("rules") or []:
        blocks.append(f"### {item.get('rule')}")
        blocks.append(f"When: {item.get('when') or 'always'}")
        blocks.append(str(item.get("text") or ""))
    owners = "none" if not material.get("owned") else ", ".join(
        str(item.get("rule")) for item in (material.get("rules") or [])
    )
    invariant = str(material.get("invariant") or "")
    return ENTAILMENT_PROMPT.format(
        concept=material.get("concept") or "",
        invariant=invariant,
        owners=owners,
        rules="\n".join(blocks) or "(no rules)",
    )


def _filter_entailment(rule: str, material: Mapping[str, Any], reply: str) -> list[LlmFinding]:
    """Keep a warning when the guarantee is missing or its sentence is not verbatim."""
    del rule
    concept = str(material.get("concept") or "")
    invariant = str(material.get("invariant") or "")
    source = "\n".join(
        f"{item.get('when') or ''}\n{item.get('text') or ''}"
        for item in (material.get("rules") or [])
    )
    parsed = parse_json_object(reply or "")
    guaranteed = False
    sentence = ""
    named = ""
    if isinstance(parsed, dict):
        guaranteed = parsed.get("guaranteed") is True
        sentence = str(parsed.get("sentence") or "")
        named = str(parsed.get("rule") or "")
        echoed = str(parsed.get("invariant") or "")
        if echoed and echoed != invariant:
            guaranteed = False
            sentence = ""
    quote_ok = bool(sentence) and sentence in source
    if guaranteed and quote_ok and material.get("owned"):
        return []
    if guaranteed and quote_ok:
        who = named or "A rule"
        return [LlmFinding(
            concept, concept, invariant, sentence,
            f"{who} states this invariant. No rule owns {concept}.",
            "warning",
        )]
    if material.get("owned"):
        explanation = "The owner rule does not guarantee this invariant."
    else:
        explanation = f"No rule states this invariant. No rule owns {concept}."
    return [LlmFinding(concept, concept, invariant, "", explanation, "warning")]


def _read_prompt(rule: str, material: Mapping[str, Any]) -> str:
    names = material.get("names") or []
    return READ_PRESCRIBE_PROMPT.format(
        rule=rule,
        when=material.get("when") or "always",
        text=material.get("text") or "",
        names="\n".join(f"- {name}" for name in names) or "(none)",
    )


def _filter_mentions(rule: str, material: Mapping[str, Any], reply: str) -> list[LlmFinding]:
    """Keep classifications whose name and sentence are copied from the rule. Relation lives in invariant."""
    parsed = parse_json_object(reply or "")
    rows = parsed.get("mentions") if isinstance(parsed, dict) else None
    if not isinstance(rows, list):
        return []
    source = f"{material.get('when') or ''}\n{material.get('text') or ''}"
    allowed = {str(name) for name in (material.get("names") or [])}
    kept: list[LlmFinding] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "")
        sentence = str(row.get("sentence") or "")
        relation = str(row.get("relation") or "").strip().lower()
        if name not in allowed or relation not in {"read", "prescription"}:
            continue
        if not sentence or sentence not in source:
            continue
        if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])", sentence):
            continue
        kept.append(LlmFinding(rule, name, relation, sentence, relation, "warning"))
    return kept


def _ownership_report(
    rule: str, classified: list[LlmFinding], material: Mapping[str, Any]
) -> list[LlmFinding]:
    """Unowned prescriptions, and reads of a name the deterministic checker says this rule owns."""
    owned = {str(name) for name in (material.get("owned") or [])}
    reported: list[LlmFinding] = []
    for item in classified:
        if item.invariant == "prescription" and item.concept not in owned:
            reported.append(LlmFinding(
                rule,
                item.concept,
                "prescription",
                item.sentence,
                f"Prescribes {item.concept}, which this rule does not own.",
                "warning",
            ))
        elif item.invariant == "read" and item.concept in owned:
            reported.append(LlmFinding(
                rule,
                item.concept,
                "read",
                item.sentence,
                f"Classified as a read, but this rule owns {item.concept}.",
                "warning",
            ))
    return reported


def _mentioned_names(when: str, text: str, concepts: Sequence[str], objects: Sequence[str]) -> list[str]:
    blob = f"{when}\n{text}"
    names: list[str] = []
    for name in list(concepts) + list(objects):
        if name in names:
            continue
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(str(name))}(?![A-Za-z0-9_])", blob):
            names.append(str(name))
    return names


def _prompt(rule: str, material: Mapping[str, Any]) -> str:
    blocks: list[str] = []
    glossary = material.get("glossary") or {}
    for name, entry in glossary.items():
        blocks.append(f"Concept {name}")
        for bullet in entry.get("invariants") or []:
            blocks.append(f"- {bullet}")
    return ANALYSIS_PROMPT.format(
        rule=rule,
        when=material.get("when") or "always",
        text=material.get("text") or "",
        invariants="\n".join(blocks) or "(none)",
    )


def _filter(rule: str, material: Mapping[str, Any], reply: str) -> list[LlmFinding]:
    parsed = parse_json_object(reply or "")
    rows = parsed.get("findings") if isinstance(parsed, dict) else None
    if not isinstance(rows, list):
        return []
    source = f"{material.get('when') or ''}\n{material.get('text') or ''}"
    glossary = material.get("glossary") or {}
    bullets = {
        name: list(entry.get("invariants") or [])
        for name, entry in glossary.items()
        if isinstance(entry, dict)
    }
    kept: list[LlmFinding] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        concept = str(row.get("concept") or "")
        sentence = str(row.get("sentence") or "")
        invariant = str(row.get("invariant") or "")
        if concept not in bullets or not sentence or sentence not in source:
            continue
        if not any(invariant and invariant in str(bullet) for bullet in bullets[concept]):
            continue
        severity = str(row.get("severity") or "warning").lower()
        if severity not in {"warning", "error"}:
            severity = "warning"
        explanation = str(row.get("explanation") or "").strip() or "Contradicts or weakens the invariant."
        kept.append(LlmFinding(rule, concept, invariant, sentence, explanation, severity))
    return kept


def _relevant(
    when: str, text: str, contract: Mapping[str, Any], glossary: Mapping[str, Any]
) -> dict[str, Any]:
    names: list[str] = []
    for name in _prescribes(contract):
        if name in glossary and name not in names:
            names.append(name)
    blob = f"{when}\n{text}"
    for name in glossary:
        if name in names:
            continue
        if re.search(rf"(?<![A-Za-z0-9_]){re.escape(str(name))}(?![A-Za-z0-9_])", blob):
            names.append(str(name))
    selected: dict[str, Any] = {}
    for name in names:
        entry = glossary[name]
        if not isinstance(entry, dict):
            continue
        invariants = _invariants(entry)
        if invariants:
            selected[name] = {"definition": entry.get("definition") or "", "invariants": invariants}
    return selected


def _invariants(entry: Mapping[str, Any]) -> list[str]:
    raw = entry.get("invariants")
    if isinstance(raw, str) and raw.strip():
        return [raw.strip()]
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    return []


def _prescribes(contract: Mapping[str, Any]) -> list[str]:
    raw = contract.get("Prescribes", contract.get("prescribes", []))
    if isinstance(raw, list):
        return [str(item).strip() for item in raw if str(item).strip()]
    if isinstance(raw, str):
        return [part.strip() for part in raw.split(",") if part.strip()]
    return []


def _when(contract: Mapping[str, Any]) -> str:
    raw = contract.get("When", contract.get("when", ""))
    return raw.strip() if isinstance(raw, str) else ""


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _log_analysis(
    event: str,
    level_name: str,
    kind: str,
    rule: str,
    key: str,
    model: str,
    *,
    prompt: str = "",
    response: str = "",
    usage: Any = None,
) -> None:
    from .log import log_compile

    fields: dict[str, Any] = {
        "level": level_name,
        "analysis": kind,
        "rule": rule,
        "key": key,
        "model": model,
    }
    if prompt:
        fields["prompt"] = prompt
    if response:
        fields["response"] = response
    if usage is not None:
        fields["usage"] = {
            "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
            "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
        }
    log_compile(event, **fields)


def _log_skip_once() -> None:
    global _skip_logged
    if _skip_logged:
        return
    _skip_logged = True
    logger.info("prompt-as-code llm check skipped: no API key configured")
    from .log import log_compile

    env_name = llm_key_env_for_provider(default_provider())
    log_compile("llm_skip", reason="missing API key", env=env_name, provider=default_provider())


async def _complete(client: Any, prompt: str, model: str, reasoning: str) -> tuple[str, LLMUsage | None]:
    method = getattr(client, "generate_with_usage", None)
    if method is not None:
        try:
            result = await method(prompt, model=model, reasoning_effort=reasoning)
        except TypeError:
            result = await method(prompt, model=model)
        usage = getattr(result, "usage", None)
        text = getattr(result, "text", None)
        if text is None and isinstance(result, str):
            return result, usage if isinstance(usage, LLMUsage) else None
        return str(text or ""), usage if isinstance(usage, LLMUsage) else None
    return str(await client.generate(prompt, model=model)), None
