"""Turn-time rule split: always-on prefix, selected conditional suffix, safe fallbacks."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping

from .clients import selector_model, selector_provider, selector_setting
from .compile import lookup_compiled
from .config import ENGINE_ALWAYS_ON, enabled
from .dag import expand_causal, topological_order
from .hashutil import behaviors_sha256, rule_sha256
from .log import client_fields, log_event, usage_fields
from .selector import select_headers, terse_state


@dataclass
class TurnPlan:
    prefix: dict[str, str]
    suffix: dict[str, str]
    fallback: str = ""
    selected: list[str] = field(default_factory=list)
    expanded: list[str] = field(default_factory=list)
    order: list[str] = field(default_factory=list)
    omitted: list[str] = field(default_factory=list)
    selector_ms: float = 0.0
    sha256: str = ""
    candidate_count: int = 0
    select_metrics: dict[str, Any] = field(default_factory=dict)

    @property
    def uses_suffix(self) -> bool:
        return not self.fallback


def _author_subset(behaviors: Mapping[str, str], keys: list[str]) -> dict[str, str]:
    wanted = set(keys)
    return {key: behaviors[key] for key in behaviors if key in wanted}


def all_rules_plan(behaviors: Mapping[str, str], reason: str) -> TurnPlan:
    """Safe fallback: every rule stays in the cached prefix, author order."""
    prefix = dict(behaviors)
    return TurnPlan(
        prefix=prefix,
        suffix={},
        fallback=reason,
        selected=[],
        expanded=[],
        order=list(behaviors.keys()),
        omitted=[],
        sha256=behaviors_sha256(behaviors),
        candidate_count=0,
    )


def classify_rules(
    behaviors: Mapping[str, str],
    compiled: Mapping[str, Any] | None,
) -> tuple[list[str], list[str], list[str]]:
    """Return (always_on_or_fallback, conditional, uncompiled) in author order."""
    prefix: list[str] = []
    conditional: list[str] = []
    uncompiled: list[str] = []
    rules_meta = compiled.get("rules") if isinstance(compiled, Mapping) else None
    hashes = compiled.get("rule_hashes") if isinstance(compiled, Mapping) else None
    if not isinstance(rules_meta, Mapping):
        return list(behaviors.keys()), [], list(behaviors.keys())
    for key, text in behaviors.items():
        meta = rules_meta.get(key)
        current_hash = rule_sha256(text)
        stored_hash = ""
        if isinstance(hashes, Mapping):
            stored_hash = str(hashes.get(key) or "")
        if not isinstance(meta, Mapping) or (stored_hash and stored_hash != current_hash):
            prefix.append(key)
            uncompiled.append(key)
            continue
        always_on = bool(meta.get("always_on")) or key in ENGINE_ALWAYS_ON
        if always_on:
            prefix.append(key)
        else:
            conditional.append(key)
    return prefix, conditional, uncompiled


def split_for_prompt(
    behaviors: Mapping[str, str],
    compiled: Mapping[str, Any] | None,
    selected_conditional: list[str],
) -> TurnPlan:
    prefix_keys, conditional, uncompiled = classify_rules(behaviors, compiled)
    edges = []
    if isinstance(compiled, Mapping) and isinstance(compiled.get("causal_edges"), list):
        edges = [e for e in compiled["causal_edges"] if isinstance(e, Mapping)]
    seeds = [key for key in selected_conditional if key in conditional]
    expanded = [key for key in expand_causal(seeds, edges) if key in conditional]
    order = topological_order(expanded, edges, list(behaviors.keys()))
    prefix = _author_subset(behaviors, prefix_keys)
    suffix = {key: behaviors[key] for key in order if key in behaviors}
    omitted = [key for key in conditional if key not in suffix]
    return TurnPlan(
        prefix=prefix,
        suffix=suffix,
        fallback="",
        selected=seeds,
        expanded=expanded,
        order=order,
        omitted=omitted,
        sha256=behaviors_sha256(behaviors),
        candidate_count=len(conditional),
    )


def _selector_defaults() -> dict[str, Any]:
    thinking = selector_setting("THINKING").lower() not in ("off", "false", "0", "no")
    return client_fields(
        None,
        provider=selector_provider(),
        model=selector_model(),
        thinking=thinking,
        reasoning_effort=selector_setting("REASONING_EFFORT") or None,
    )


def _log_select(
    plan: TurnPlan,
    *,
    level_name: str,
    trigger: str,
    picked: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    picked = picked or {}
    role = {
        "provider": picked.get("provider") or _selector_defaults()["provider"],
        "model": picked.get("model") or _selector_defaults()["model"],
        "thinking": picked.get("thinking") if "thinking" in picked else _selector_defaults()["thinking"],
        "reasoning_effort": picked.get("reasoning_effort", _selector_defaults()["reasoning_effort"]),
    }
    costs = {
        "input_tokens": int(picked.get("input_tokens") or 0),
        "output_tokens": int(picked.get("output_tokens") or 0),
        "reasoning_tokens": int(picked.get("reasoning_tokens") or 0),
        "cached_tokens": int(picked.get("cached_tokens") or 0),
        "cost_usd": picked.get("cost_usd", None),
        "cost_source": picked.get("cost_source", None),
    }
    if not picked:
        costs = usage_fields(None)
    row = log_event(
        "select",
        level_name=level_name,
        content_hash=plan.sha256,
        trigger=trigger,
        latency_ms=plan.selector_ms,
        cache_hit=False,
        candidate_count=plan.candidate_count,
        selected_keys=list(plan.selected),
        dag_expanded_keys=list(plan.expanded),
        final_order=list(plan.order),
        fallback_reason=plan.fallback,
        **role,
        **costs,
    )
    plan.select_metrics = row
    return row


async def prepare_turn(
    behaviors: Mapping[str, str],
    *,
    command: str,
    objects: Mapping[str, Any] | None = None,
    states: Mapping[str, Any] | None = None,
    arrival: bool = False,
    client: Any = None,
    level_name: str = "",
    trigger: str = "turn",
) -> TurnPlan:
    """Build the prefix/suffix split for one turn. Never raises."""
    if not enabled():
        return all_rules_plan(behaviors, "flag_off")
    if arrival:
        plan = all_rules_plan(behaviors, "arrival")
        _log_select(plan, level_name=level_name, trigger=trigger or "arrival")
        return plan
    compiled = lookup_compiled(behaviors)
    if compiled is None:
        plan = all_rules_plan(behaviors, "uncompiled")
        _log_select(plan, level_name=level_name, trigger=trigger)
        return plan

    _prefix_keys, conditional, uncompiled = classify_rules(behaviors, compiled)
    if uncompiled and not conditional:
        plan = all_rules_plan(behaviors, "uncompiled_rules")
        _log_select(plan, level_name=level_name, trigger=trigger)
        return plan

    headers = {}
    rules_meta = compiled.get("rules") if isinstance(compiled.get("rules"), Mapping) else {}
    for key in conditional:
        meta = rules_meta.get(key) if isinstance(rules_meta, Mapping) else None
        header = ""
        if isinstance(meta, Mapping):
            header = str(meta.get("header") or "")
        headers[key] = header or key

    try:
        picked = await select_headers(
            headers,
            command,
            terse_state(objects, states),
            client=client,
        )
    except Exception as exc:
        plan = all_rules_plan(behaviors, f"selector_error: {exc}")
        _log_select(plan, level_name=level_name, trigger=trigger)
        return plan

    if picked.get("fallback"):
        plan = all_rules_plan(behaviors, str(picked["fallback"]))
        plan.selector_ms = float(picked.get("selector_ms") or 0.0)
        plan.candidate_count = len(conditional)
        _log_select(plan, level_name=level_name, trigger=trigger, picked=picked)
        return plan

    plan = split_for_prompt(behaviors, compiled, list(picked.get("selected") or []))
    plan.selector_ms = float(picked.get("selector_ms") or 0.0)
    _log_select(plan, level_name=level_name, trigger=trigger, picked=picked)
    return plan


def log_turn_metrics(
    plan: TurnPlan | None,
    prompt: str,
    *,
    latency_ms: float,
    usage: Any = None,
    client: Any = None,
    level_name: str = "",
    trigger: str = "turn",
    content_hash: str = "",
) -> dict[str, Any] | None:
    if plan is None:
        return None
    prefix_blob = str(plan.prefix)
    suffix_blob = str(plan.suffix)
    role = client_fields(client)
    costs = usage_fields(usage)
    if usage is None and costs["cached_tokens"] == 0:
        # Keep cached_tokens from an explicit usage object; otherwise leave zeros.
        pass
    total_turn_ms = round(float(plan.selector_ms or 0.0) + float(latency_ms or 0.0), 2)
    return log_event(
        "turn",
        level_name=level_name,
        content_hash=content_hash or plan.sha256,
        trigger=trigger,
        latency_ms=round(float(latency_ms or 0.0), 2),
        cache_hit=False,
        prefix_rule_count=len(plan.prefix),
        suffix_rule_count=len(plan.suffix),
        omitted_rule_count=len(plan.omitted),
        prefix_chars=len(prefix_blob),
        suffix_chars=len(suffix_blob),
        total_turn_ms=total_turn_ms,
        fallback_reason=plan.fallback,
        prompt_chars=len(prompt or ""),
        selector_ms=plan.selector_ms,
        **role,
        **costs,
    )
