"""Compile-time semantic check. One strong model, never a per-turn call.

The model only points at sentences that contradict or weaken an invariant.
It does not rewrite the program. A finding is kept only when its sentence and
its invariant are verbatim substrings of the rule and the glossary.

Verdicts are one JSON file per analysis key, under PROMPT_AS_CODE_ANALYSIS_CACHE_DIR
(or python/.cache/prompt_as_code_analysis when that variable is unset). A process
keeps a memory index of those files. The deterministic compile cache stays in
memory and is not written here. The key is the unit alone: one rule, one
read-vs-prescribe rule, or one invariant. Cache misses of the same kind may share
a model call, but the key does not depend on which other units are in that call.
A missing or malformed id is asked again and is not stored.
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
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from core.llm.factory import create_llm_client, llm_key_env_for_provider
from core.llm.json_extract import parse_json_object
from core.llm.usage import LLMUsage

logger = logging.getLogger("core.prompt_as_code")

ANALYSIS_PROMPT_VERSION = "1"
READ_PRESCRIBE_VERSION = "2"
ENTAILMENT_VERSION = "2"
SCHEMA_VERSION = 1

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

READ_PRESCRIBE_PROMPT = """You check one rule of a natural-language game program.
You do not rewrite the rule. You do not invent sentences.
A sentence writes when following it changes some state of the world after the turn.
Which sentences, if followed, change some state after the turn that this rule's owned concepts do not cover?
For each, copy the sentence exactly from When or Text, and name what it writes: a concept from the glossary if one fits, otherwise the object or state in the rule's words.

Rule: {rule}
When: {when}
Text:
{text}

Owned concepts:
{owned}

Glossary:
{glossary}

Reply with one JSON object and nothing else:
{{"writes": [{{"sentence": "verbatim sentence from When or Text", "writes": "what that sentence writes"}}]}}
If none, return {{"writes": []}}.
"""

ENTAILMENT_PROMPT = """You check whether rule text guarantees one invariant of a concept.
You do not rewrite the rules. You do not invent sentences or invariants.
The When and Text together guarantee the invariant when they imply it, even if no sentence is a copy of the invariant.
Copy the invariant exactly. Support a guarantee with one or more verbatim sentences copied from When or Text.

Concept: {concept}
Invariant:
{invariant}
Owned by: {owners}

Rules:
{rules}

Reply with one JSON object and nothing else:
{{"guaranteed": true, "rule": "rule name", "invariant": "{invariant}", "sentence": "one verbatim sentence from When or Text", "sentences": ["another verbatim sentence from When or Text"]}}
guaranteed is true only when the rule text implies the invariant and every supporting sentence is copied exactly from When or Text.
Put one contiguous quote in sentence. Put any further quotes in sentences.
If the text does not imply the invariant, or you have no verbatim support, return {{"guaranteed": false, "rule": "", "invariant": "{invariant}", "sentence": "", "sentences": []}}.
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
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    cost_usd: float = 0.0
    errors: int = 0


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
    """One unit per rule. The key is that rule's text, the concepts it owns, and the glossary."""
    from .check import object_writers

    behaviors = _dict(level.get("Behaviors", level.get("behaviors")))
    glossary = _dict(level.get("Glossary", level.get("glossary")))
    contracts = _dict(level.get("RuleContracts", level.get("rule_contracts")))
    writers = object_writers(level)
    glossary_ref = [
        {"name": str(name), "definition": str(entry.get("definition") or "")}
        for name, entry in glossary.items()
        if isinstance(entry, dict)
    ]
    planned: list[tuple[AnalysisUnit, str]] = []
    for rule, raw in behaviors.items():
        if not isinstance(raw, str) or not raw.strip():
            continue
        contract = contracts.get(rule) if isinstance(contracts.get(rule), dict) else {}
        when = _when(contract)
        owned_names: list[str] = []
        for name in _prescribes(contract):
            if name not in owned_names:
                owned_names.append(name)
        for obj, rules in writers.items():
            if str(rule) in rules and obj not in owned_names:
                owned_names.append(obj)
        material = {
            "when": when,
            "text": raw,
            "owned": [_owned_entry(name, glossary) for name in owned_names],
            "glossary": glossary_ref,
        }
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


class _Totals:
    def __init__(self) -> None:
        self.calls = 0
        self.cached = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.reasoning_tokens = 0
        self.cached_input_tokens = 0
        self.cost_usd = 0.0
        self.errors = 0


class _Call:
    def __init__(
        self,
        text: str = "",
        usage: LLMUsage | None = None,
        latency_ms: float = 0.0,
        attempts: int = 1,
        error: str = "",
        provider: str = "",
    ) -> None:
        self.text = text
        self.usage = usage
        self.latency_ms = latency_ms
        self.attempts = attempts
        self.error = error
        self.provider = provider


def _subject(unit: AnalysisUnit) -> tuple[str, str, str]:
    if unit.kind == "invariant_entailment":
        return (
            "concept",
            str(unit.material.get("concept") or ""),
            str(unit.material.get("invariant") or ""),
        )
    return "rule", unit.rule, ""


def _usage_numbers(usage: Any) -> dict[str, int]:
    return {
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
        "reasoning_tokens": int(getattr(usage, "reasoning_tokens", 0) or 0),
        "cached_tokens": int(getattr(usage, "cached_tokens", 0) or 0),
    }


def _account(totals: _Totals, call: _Call) -> tuple[float | None, str]:
    from core.llm.usage import account_cost

    totals.calls += 1
    numbers = _usage_numbers(call.usage)
    totals.input_tokens += numbers["input_tokens"]
    totals.output_tokens += numbers["output_tokens"]
    totals.reasoning_tokens += numbers["reasoning_tokens"]
    totals.cached_input_tokens += numbers["cached_tokens"]
    amount, status = account_cost(call.usage)
    if amount is not None:
        totals.cost_usd += amount
    if call.error:
        totals.errors += 1
    return amount, status


def _ledger_call(level_name: str, kind: str, model: str, call: _Call) -> None:
    try:
        from core.logging.llm_interactions import record_paid_call

        record_paid_call(
            source=f"prompt_as_code_{kind}",
            model=model,
            usage=call.usage,
            level=level_name,
            error=call.error or None,
            provider=call.provider or None,
        )
    except Exception:
        logger.exception("prompt-as-code cost ledger failed")


async def _resolve_pass(
    level_name: str,
    client: Any,
    model: str,
    reasoning: str,
    directory: Path,
    planned: list[tuple[AnalysisUnit, str]],
    prompter: Any,
    accept: Any,
    totals: _Totals,
) -> list[tuple[AnalysisUnit, list[LlmFinding]]]:
    from .batch import group_misses

    resolved: list[tuple[AnalysisUnit, list[LlmFinding]]] = []
    misses: list[tuple] = []
    kind = planned[0][0].kind if planned else ""
    for unit, key in planned:
        stored = _lookup(key, directory)
        if stored is None:
            misses.append((unit, key, prompter(unit.rule, unit.material)))
            continue
        totals.cached += 1
        _log_unit("cache_hit", level_name, unit, key, model, reasoning)
        resolved.append((unit, stored))
    for group in group_misses(kind, misses):
        await _run_group(
            level_name, client, model, reasoning, directory, kind, list(group), accept, totals, resolved,
        )
    return resolved


async def _run_group(
    level_name: str,
    client: Any,
    model: str,
    reasoning: str,
    directory: Path,
    kind: str,
    group: list[tuple],
    accept: Any,
    totals: _Totals,
    resolved: list[tuple[AnalysisUnit, list[LlmFinding]]],
) -> None:
    from .batch import batch_prompt, estimate_tokens, parse_batch, unit_reply, verdict_ok

    if len(group) <= 1:
        if group:
            await _run_single(
                level_name, client, model, reasoning, directory, kind, group[0], accept, totals, resolved,
            )
        return
    batch_id = uuid.uuid4().hex[:12]
    ids = [f"u{index + 1}" for index in range(len(group))]
    prompt = batch_prompt(kind, list(zip(ids, group)))
    call = await _complete(client, prompt, model, reasoning)
    amount, status = _account(totals, call)
    _ledger_call(level_name, kind, model, call)
    _log_batch(level_name, kind, model, reasoning, batch_id, group, call, amount, status, prompt)
    failed = list(group)
    if not call.error:
        parsed = parse_batch(call.text)
        failed = []
        for unit_id, item in zip(ids, group):
            obj = parsed.get(unit_id)
            if not verdict_ok(kind, obj):
                failed.append(item)
                continue
            unit, key, _single = item
            stored = accept(unit.rule, unit.material, unit_reply(obj))
            _store(key, stored, directory)
            resolved.append((unit, stored))
    failed_keys = {item[1] for item in failed}
    weights = [estimate_tokens(item[2]) for item in group]
    weight_sum = sum(weights) or 1
    numbers = _usage_numbers(call.usage)
    for item, weight in zip(group, weights):
        share = weight / weight_sum
        unit_cost = None if amount is None else round(amount * share, 8)
        missing = item[1] in failed_keys
        _log_unit(
            "batch_share" if missing else "llm_call",
            level_name, item[0], item[1], model, reasoning,
            call=call, batch_id=batch_id,
            cost_usd=unit_cost,
            cost_status="estimated" if unit_cost is not None else status,
            cost_estimated=True,
            tokens={name: int(value * share) for name, value in numbers.items()},
            error=call.error or ("missing or malformed id" if missing else ""),
        )
    if failed:
        await _retry_smaller(
            level_name, client, model, reasoning, directory, kind, failed, accept, totals, resolved,
        )


async def _retry_smaller(
    level_name: str,
    client: Any,
    model: str,
    reasoning: str,
    directory: Path,
    kind: str,
    group: list[tuple],
    accept: Any,
    totals: _Totals,
    resolved: list[tuple[AnalysisUnit, list[LlmFinding]]],
) -> None:
    if len(group) <= 1:
        if group:
            await _run_single(
                level_name, client, model, reasoning, directory, kind, group[0], accept, totals, resolved,
            )
        return
    mid = len(group) // 2
    await _run_group(
        level_name, client, model, reasoning, directory, kind, group[:mid], accept, totals, resolved,
    )
    await _run_group(
        level_name, client, model, reasoning, directory, kind, group[mid:], accept, totals, resolved,
    )


async def _run_single(
    level_name: str,
    client: Any,
    model: str,
    reasoning: str,
    directory: Path,
    kind: str,
    item: tuple,
    accept: Any,
    totals: _Totals,
    resolved: list[tuple[AnalysisUnit, list[LlmFinding]]],
) -> None:
    from .batch import verdict_ok

    unit, key, prompt = item
    call = await _complete(client, prompt, model, reasoning)
    amount, status = _account(totals, call)
    _ledger_call(level_name, kind, model, call)
    if call.error:
        _log_unit(
            "llm_error", level_name, unit, key, model, reasoning,
            call=call, error=call.error, prompt=prompt,
        )
        return
    obj = parse_json_object(call.text or "")
    if not verdict_ok(kind, obj if isinstance(obj, dict) else None):
        totals.errors += 1
        _log_unit(
            "llm_error", level_name, unit, key, model, reasoning,
            call=call, error="malformed verdict", prompt=prompt, response=call.text,
        )
        return
    stored = accept(unit.rule, unit.material, call.text)
    _store(key, stored, directory)
    resolved.append((unit, stored))
    _log_unit(
        "llm_call", level_name, unit, key, model, reasoning,
        call=call, prompt=prompt, response=call.text,
        cost_usd=amount, cost_status=status, cost_estimated=status == "estimated",
    )


def _log_unit(
    event: str,
    level_name: str,
    unit: AnalysisUnit,
    key: str,
    model: str,
    reasoning: str,
    *,
    call: _Call | None = None,
    prompt: str = "",
    response: str = "",
    error: str = "",
    batch_id: str = "",
    cost_usd: float | None = None,
    cost_status: str = "",
    cost_estimated: bool = False,
    tokens: dict[str, int] | None = None,
) -> None:
    from .log import log_compile

    subject_type, subject, invariant = _subject(unit)
    fields: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "level": level_name,
        "analysis": unit.kind,
        "subject_type": subject_type,
        "subject": subject,
        "key": key,
        "model": model,
        "reasoning_effort": reasoning,
        "cost_estimated": cost_estimated,
    }
    if invariant:
        fields["invariant"] = invariant
    if batch_id:
        fields["batch_id"] = batch_id
    if call is not None:
        fields["provider"] = call.provider
        fields["latency_ms"] = round(call.latency_ms, 2)
        fields["retries"] = max(0, call.attempts - 1)
        numbers = tokens if tokens is not None else _usage_numbers(call.usage)
        fields.update(numbers)
    if cost_usd is not None:
        fields["cost_usd"] = cost_usd
    if cost_status:
        fields["cost_status"] = cost_status
    if error:
        fields["error"] = error
    if prompt:
        fields["prompt"] = prompt
    if response:
        fields["response"] = response
    log_compile(event, **fields)


def _log_batch(
    level_name: str,
    kind: str,
    model: str,
    reasoning: str,
    batch_id: str,
    group: list[tuple],
    call: _Call,
    amount: float | None,
    status: str,
    prompt: str,
) -> None:
    from .log import log_compile

    log_compile(
        "batch",
        schema_version=SCHEMA_VERSION,
        level=level_name,
        analysis=kind,
        batch_id=batch_id,
        unit_keys=[item[1] for item in group],
        size=len(group),
        provider=call.provider,
        model=model,
        reasoning_effort=reasoning,
        latency_ms=round(call.latency_ms, 2),
        retries=max(0, call.attempts - 1),
        cost_usd=amount,
        cost_status=status,
        error=call.error,
        prompt=prompt,
        response=call.text,
        **_usage_numbers(call.usage),
    )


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
    totals = _Totals()
    by_rule: dict[str, list[LlmFinding]] = {}
    for planned, prompter, accept, report_ownership in passes:
        resolved = await _resolve_pass(
            level_name, client, model, reasoning, directory, planned, prompter, accept, totals,
        )
        for unit, stored in resolved:
            exposed = _ownership_report(unit.rule, stored, unit.material) if report_ownership else stored
            by_rule.setdefault(unit.rule, []).extend(exposed)
    calls = totals.calls
    cached = totals.cached
    input_tokens = totals.input_tokens
    output_tokens = totals.output_tokens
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
        reasoning_tokens=totals.reasoning_tokens,
        cached_tokens=totals.cached_input_tokens,
        cost_usd=totals.cost_usd,
        errors=totals.errors,
    )


def schedule_level_analysis(
    level_name: str,
    level: Mapping[str, Any],
    client: Any = None,
    *,
    trigger: str = "load",
) -> None:
    """Log the compile pass, run the checker, and refresh stale units.

    Returns immediately. The checker runs on every trigger, including start,
    even when the model is skipped. Never raises into the request.
    """
    try:
        started = time.perf_counter()
        snapshot = json.loads(json.dumps(level, default=str))
        model = default_model()
        directory = analysis_cache_dir()
        program_sha, glossary_sha, counts, misses = _pass_identity(snapshot, model, directory)
        _log_pass(
            "compile_start", level_name, trigger, program_sha, glossary_sha, counts,
        )
        _log_checker(level_name, snapshot)
        can_call = client is not None or client_configured()
        skipped = None
        if misses and not can_call:
            _log_skip_once()
            env_name = llm_key_env_for_provider(default_provider())
            skipped = f"missing {env_name}"

        async def finish(run: LlmRun | None, error: str = "") -> None:
            wall_ms = round((time.perf_counter() - started) * 1000, 2)
            calls = 0 if run is None else run.calls
            _log_pass(
                "compile_end", level_name, trigger, program_sha, glossary_sha, counts,
                cache_hits=sum(counts.values()) - misses,
                cache_misses=misses,
                calls=calls,
                skipped=skipped,
                errors=(0 if run is None else run.errors) + (1 if error else 0),
                wall_ms=wall_ms,
                input_tokens=0 if run is None else run.input_tokens,
                output_tokens=0 if run is None else run.output_tokens,
                reasoning_tokens=0 if run is None else run.reasoning_tokens,
                cached_tokens=0 if run is None else run.cached_tokens,
                cost_usd=None if run is None else run.cost_usd,
                error=error,
            )
            if run is not None and (run.calls or run.input_tokens or run.output_tokens):
                from .log import add_level_usage

                add_level_usage(
                    level_name,
                    calls=run.calls,
                    input_tokens=run.input_tokens,
                    output_tokens=run.output_tokens,
                    reasoning_tokens=run.reasoning_tokens,
                    cached_tokens=run.cached_tokens,
                    cost_usd=run.cost_usd,
                )

        if misses and can_call:
            async def run() -> None:
                active = client if client is not None else analysis_client()
                result: LlmRun | None = None
                error = ""
                try:
                    result = await refresh_level(level_name, snapshot, active, model=model)
                except Exception as exc:
                    error = str(exc)
                    logger.exception("prompt-as-code llm check failed for %s", level_name)
                finally:
                    if client is None:
                        close = getattr(active, "close", None)
                        if close is not None:
                            try:
                                await close()
                            except Exception:
                                logger.exception("prompt-as-code analysis client close failed")
                    await finish(result, error)

            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None
            if loop is not None:
                loop.create_task(run())
                return
            threading.Thread(
                target=lambda: asyncio.run(run()), name="prompt-as-code-llm", daemon=True,
            ).start()
            return

        # Warm cache, or no key: still record the pass. Hits are logged here;
        # a background refresh logs them when it actually runs.
        _log_cached_hits(level_name, snapshot, model, directory)
        wall_ms = round((time.perf_counter() - started) * 1000, 2)
        _log_pass(
            "compile_end", level_name, trigger, program_sha, glossary_sha, counts,
            cache_hits=sum(counts.values()) - misses,
            cache_misses=misses,
            calls=0,
            skipped=skipped,
            errors=0,
            wall_ms=wall_ms,
            input_tokens=0,
            output_tokens=0,
            reasoning_tokens=0,
            cached_tokens=0,
            cost_usd=0.0,
        )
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


def _support_quotes(parsed: Mapping[str, Any]) -> list[str]:
    """Verbatim quotes the model offered, one field or a list. Order is kept, duplicates dropped."""
    quotes: list[str] = []
    primary = parsed.get("sentence")
    if isinstance(primary, str) and primary.strip():
        quotes.append(primary)
    extra = parsed.get("sentences")
    if isinstance(extra, list):
        for item in extra:
            if isinstance(item, str) and item.strip() and item not in quotes:
                quotes.append(item)
    return quotes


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
        named = str(parsed.get("rule") or "")
        echoed = str(parsed.get("invariant") or "")
        quotes = _support_quotes(parsed)
        if echoed and echoed != invariant:
            guaranteed = False
            quotes = []
        if quotes and all(quote in source for quote in quotes):
            sentence = "\n".join(quotes)
        else:
            guaranteed = False
            sentence = ""
    quote_ok = bool(sentence) and all(part in source for part in sentence.split("\n") if part)
    if guaranteed and quote_ok and material.get("owned"):
        return []
    if guaranteed and quote_ok:
        who = named or "A rule"
        return [LlmFinding(
            concept, concept, invariant, sentence,
            f"{who} quotes support for this invariant. No rule owns {concept}.",
            "warning",
        )]
    if material.get("owned"):
        explanation = "The owner rule does not guarantee this invariant."
    else:
        explanation = f"No rule states this invariant. No rule owns {concept}."
    return [LlmFinding(concept, concept, invariant, "", explanation, "warning")]


def _owned_entry(name: str, glossary: Mapping[str, Any]) -> dict[str, Any]:
    entry = glossary.get(name) if isinstance(glossary.get(name), dict) else {}
    return {
        "name": name,
        "definition": str(entry.get("definition") or ""),
        "invariants": _invariants(entry) if entry else [],
    }


def _coverage_owned_text(owned: Any) -> str:
    if not isinstance(owned, list) or not owned:
        return "(none)"
    lines: list[str] = []
    for item in owned:
        if isinstance(item, str):
            lines.append(f"- {item}")
            continue
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        definition = str(item.get("definition") or "")
        lines.append(f"- {name}: {definition}" if definition else f"- {name}")
        for bullet in item.get("invariants") or []:
            lines.append(f"  - {bullet}")
    return "\n".join(lines) or "(none)"


def _coverage_glossary_text(glossary: Any) -> str:
    if not isinstance(glossary, list) or not glossary:
        return "(none)"
    lines: list[str] = []
    for item in glossary:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        definition = str(item.get("definition") or "")
        lines.append(f"- {name}: {definition}" if definition else f"- {name}")
    return "\n".join(lines) or "(none)"


def _owned_names(material: Mapping[str, Any]) -> set[str]:
    names: set[str] = set()
    for item in material.get("owned") or []:
        if isinstance(item, dict):
            name = str(item.get("name") or "")
        else:
            name = str(item or "")
        if name:
            names.add(name)
    return names


def _read_prompt(rule: str, material: Mapping[str, Any]) -> str:
    return READ_PRESCRIBE_PROMPT.format(
        rule=rule,
        when=material.get("when") or "always",
        text=material.get("text") or "",
        owned=_coverage_owned_text(material.get("owned")),
        glossary=_coverage_glossary_text(material.get("glossary")),
    )


def _filter_mentions(rule: str, material: Mapping[str, Any], reply: str) -> list[LlmFinding]:
    """Keep writes whose sentence is a verbatim substring of When or Text."""
    parsed = parse_json_object(reply or "")
    rows = parsed.get("writes") if isinstance(parsed, dict) else None
    if not isinstance(rows, list):
        return []
    source = f"{material.get('when') or ''}\n{material.get('text') or ''}"
    kept: list[LlmFinding] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        sentence = str(row.get("sentence") or "")
        target = str(row.get("writes") or "").strip()
        if not target or not sentence or sentence not in source:
            continue
        key = (target, sentence)
        if key in seen:
            continue
        seen.add(key)
        kept.append(LlmFinding(rule, target, "", sentence, "", "warning"))
    return kept


def _ownership_report(
    rule: str, classified: list[LlmFinding], material: Mapping[str, Any]
) -> list[LlmFinding]:
    """Drop a write the rule's owned concepts already cover. A read is never a violation."""
    owned = _owned_names(material)
    reported: list[LlmFinding] = []
    for item in classified:
        if item.concept in owned:
            continue
        reported.append(LlmFinding(
            rule,
            item.concept,
            "",
            item.sentence,
            f"Writes {item.concept}, which the concepts this rule owns do not cover.",
            "warning",
        ))
    return reported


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


def _behaviors_glossary_contracts(level: Mapping[str, Any]) -> tuple[dict, dict | None, dict | None]:
    behaviors = level.get("Behaviors") or level.get("behaviors") or {}
    glossary = level.get("Glossary") or level.get("glossary")
    contracts = level.get("RuleContracts") or level.get("rule_contracts")
    if not isinstance(behaviors, dict):
        behaviors = {}
    return (
        behaviors,
        glossary if isinstance(glossary, dict) else None,
        contracts if isinstance(contracts, dict) else None,
    )


def _planned_by_kind(level: Mapping[str, Any], model: str) -> dict[str, list[tuple[AnalysisUnit, str]]]:
    return {
        "rule": plan_rule_units(level, model),
        "read_vs_prescribe": plan_read_units(level, model),
        "invariant_entailment": plan_entailment_units(level, model),
    }


def _pass_identity(
    level: Mapping[str, Any], model: str, directory: Path,
) -> tuple[str, str, dict[str, int], int]:
    from .compile import glossary_sha256, program_sha256

    behaviors, glossary, contracts = _behaviors_glossary_contracts(level)
    planned = _planned_by_kind(level, model)
    misses = sum(
        1
        for units in planned.values()
        for _unit, key in units
        if _lookup(key, directory) is None
    )
    return (
        program_sha256(behaviors, glossary, contracts),
        glossary_sha256(glossary),
        {kind: len(units) for kind, units in planned.items()},
        misses,
    )


def _log_pass(event: str, level_name: str, trigger: str, program_sha: str, glossary_sha: str, counts: dict[str, int], **extra: Any) -> None:
    from .log import log_compile

    log_compile(
        event,
        schema_version=SCHEMA_VERSION,
        level=level_name,
        trigger=trigger,
        program_sha256=program_sha,
        glossary_sha256=glossary_sha,
        units=counts,
        **extra,
    )


def _log_checker(level_name: str, level: Mapping[str, Any]) -> None:
    from .check import finding_records
    from .log import findings_path, log_compile, write_findings

    findings = finding_records(level)
    write_findings(level_name, findings, analysis=False)
    errors = sum(1 for item in findings if item.get("severity") == "error")
    warnings = sum(1 for item in findings if item.get("severity") == "warning")
    log_compile(
        "checker",
        schema_version=SCHEMA_VERSION,
        level=level_name,
        errors=errors,
        warnings=warnings,
        findings_path=str(findings_path(level_name, analysis=False)),
    )


def _log_cached_hits(level_name: str, level: Mapping[str, Any], model: str, directory: Path) -> None:
    reasoning = default_reasoning()
    for units in _planned_by_kind(level, model).values():
        for unit, key in units:
            if _lookup(key, directory) is None:
                continue
            _log_unit("cache_hit", level_name, unit, key, model, reasoning)


def _log_skip_once() -> None:
    global _skip_logged
    if _skip_logged:
        return
    _skip_logged = True
    logger.info("prompt-as-code llm check skipped: no API key configured")
    from .log import log_compile

    env_name = llm_key_env_for_provider(default_provider())
    log_compile(
        "llm_skip",
        schema_version=SCHEMA_VERSION,
        reason="missing API key",
        env=env_name,
        provider=default_provider(),
    )


async def _complete(client: Any, prompt: str, model: str, reasoning: str) -> _Call:
    provider = str(getattr(client, "provider", "") or default_provider())
    started = time.perf_counter()
    try:
        method = getattr(client, "generate_with_usage", None)
        if method is not None:
            try:
                result = await method(prompt, model=model, reasoning_effort=reasoning)
            except TypeError:
                result = await method(prompt, model=model)
            usage = getattr(result, "usage", None)
            text = getattr(result, "text", None)
            if text is None and isinstance(result, str):
                body = result
            else:
                body = str(text or "")
            if not isinstance(usage, LLMUsage):
                usage = None
        else:
            body = str(await client.generate(prompt, model=model))
            usage = None
    except Exception as exc:
        attempts = int(getattr(client, "last_attempts", 1) or 1)
        return _Call(
            latency_ms=(time.perf_counter() - started) * 1000,
            attempts=attempts,
            error=f"{type(exc).__name__}: {exc}",
            provider=provider,
        )
    attempts = int(getattr(client, "last_attempts", 1) or 1)
    return _Call(
        text=body,
        usage=usage,
        latency_ms=(time.perf_counter() - started) * 1000,
        attempts=attempts,
        provider=provider,
    )
