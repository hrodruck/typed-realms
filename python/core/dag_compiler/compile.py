"""Three-pass Behavior DAG compile + semantic lint, plus deterministic graph checks."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Mapping

from .client import JsonCompleter
from .dag import blast_radius, find_cycles, topological_order
from .hashutil import behaviors_sha256, rule_hashes
from .log import merge_usage
from .pinned import PINNED_ENGINE_ALWAYS_ON, merge_always_on, pinned_keys_present
from .prompts import PASS1_PROMPT, PASS2A_PROMPT, PASS2B_PROMPT
from .validate import extract_json_object

WARNING_KINDS = ("multi_writer", "dead_rule", "cycle_or_coupling", "mixed_responsibility")


def format_objects(objects: Mapping[str, Any] | None) -> str:
    lines = []
    for key, value in (objects or {}).items():
        if isinstance(value, Mapping):
            state = str(value.get("state") or "").strip()
            in_grid = value.get("in_grid", "")
            lines.append(f"- {key} (in_grid={in_grid}): {state}")
        else:
            lines.append(f"- {key}: {value}")
    return "\n".join(lines) if lines else "(none)"


def format_behaviors(behaviors: Mapping[str, str]) -> str:
    return "\n".join(f"- {k}: {v}" for k, v in behaviors.items())


def normalize_pass1(
    raw: Mapping[str, Any], behaviors: Mapping[str, str]
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    raw_rules = raw.get("rules") if isinstance(raw.get("rules"), Mapping) else {}
    rules: dict[str, Any] = {}
    for key in behaviors:
        meta = raw_rules.get(key) if isinstance(raw_rules.get(key), Mapping) else {}
        always_on = merge_always_on(key, bool(meta.get("always_on")))
        rules[key] = {
            "header": str(meta.get("header") or key).strip(),
            "always_on": always_on,
            "pinned_engine": key in PINNED_ENGINE_ALWAYS_ON,
            "reads": [str(x).strip() for x in (meta.get("reads") or []) if str(x).strip()],
            "writes": [str(x).strip() for x in (meta.get("writes") or []) if str(x).strip()],
        }
    edges: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for edge in raw.get("causal_edges") or []:
        if not isinstance(edge, Mapping):
            continue
        src = str(edge.get("from") or "").strip()
        dst = str(edge.get("to") or "").strip()
        why = str(edge.get("why") or "").strip()
        if src in behaviors and dst in behaviors and src != dst and (src, dst) not in seen:
            seen.add((src, dst))
            edges.append({"from": src, "to": dst, "why": why})
    return rules, edges


def dedupe_warnings(warnings: list[dict[str, Any]], valid_keys: set[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, tuple[str, ...], str]] = set()
    for warning in warnings:
        if not isinstance(warning, Mapping):
            continue
        kind = str(warning.get("kind") or "").strip()
        rules = [str(r).strip() for r in (warning.get("rules") or []) if str(r).strip() in valid_keys]
        if not kind or not rules:
            continue
        topic = str(warning.get("facet_or_topic") or "").strip()
        sig = (kind, tuple(sorted(set(rules))), topic.lower()[:48])
        if sig in seen:
            continue
        seen.add(sig)
        out.append({
            "kind": kind,
            "severity": str(warning.get("severity") or "medium").strip().lower(),
            "rules": rules,
            "facet_or_topic": topic,
            "detail": str(warning.get("detail") or "").strip(),
            "suggested_fix": str(warning.get("suggested_fix") or "").strip(),
            "source_pass": str(warning.get("source_pass") or ""),
        })
    return out


def cycle_warnings(cycles: list[list[str]], valid_keys: set[str]) -> list[dict[str, Any]]:
    warnings: list[dict[str, Any]] = []
    for cycle in cycles:
        rules = [name for name in cycle if name in valid_keys]
        if cycle and cycle[0] == cycle[-1] and rules and rules[0] == rules[-1]:
            rules = rules[:-1]
        rules = list(dict.fromkeys(rules))
        if len(rules) < 2:
            continue
        path = " -> ".join(cycle)
        warnings.append({
            "kind": "cycle_or_coupling",
            "severity": "high",
            "rules": rules,
            "facet_or_topic": "causal cycle",
            "detail": f"Deterministic graph check found a cycle: {path}",
            "suggested_fix": (
                "Break the same-turn causal cycle by editing the coupled rules so one "
                "no longer triggers the other, without adding rule-name cross-references."
            ),
            "source_pass": "dag",
        })
    return warnings


def warning_counts(warnings: list[Mapping[str, Any]]) -> dict[str, int]:
    return {kind: sum(1 for w in warnings if w.get("kind") == kind) for kind in WARNING_KINDS}


def graph_checks(behaviors: Mapping[str, str], edges: list[dict[str, str]]) -> dict[str, Any]:
    cycles = find_cycles(edges)
    blast_map = {key: blast_radius(key, edges) for key in behaviors}
    max_blast = max(blast_map.values()) if blast_map else 0
    max_blast_rules = sorted(k for k, v in blast_map.items() if v == max_blast and max_blast > 0)
    topo = topological_order(list(behaviors.keys()), edges, list(behaviors.keys()))
    return {
        "cycles": cycles,
        "cycle_count": len(cycles),
        "edge_count": len(edges),
        "max_blast_radius": max_blast,
        "max_blast_rules": max_blast_rules,
        "blast_radius_by_rule": {
            k: v for k, v in sorted(blast_map.items(), key=lambda kv: -kv[1]) if v > 0
        },
        "topological_order": topo,
    }


def is_clean(artifact: Mapping[str, Any]) -> bool:
    warnings = artifact.get("semantic_warnings") or []
    cycles = ((artifact.get("graph_checks") or {}).get("cycle_count")) or 0
    return len(warnings) == 0 and int(cycles) == 0


async def compile_and_lint(
    *,
    behaviors: Mapping[str, str],
    objects: Mapping[str, Any] | None,
    completer: JsonCompleter,
    level_file: str = "",
    model: str = "",
    effort: str = "",
) -> dict[str, Any]:
    pinned_present = pinned_keys_present(dict(behaviors))
    obj_txt = format_objects(objects)
    beh_txt = format_behaviors(behaviors)

    p1_prompt = PASS1_PROMPT.format(
        pinned=", ".join(pinned_present) or "(none)",
        objects=obj_txt,
        behaviors=beh_txt,
    )
    p1 = await completer.complete(p1_prompt, label="pass1")
    rules, edges = normalize_pass1(p1.data, behaviors)

    facets_compact = json.dumps(
        {k: {"reads": v["reads"], "writes": v["writes"]} for k, v in rules.items()},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    edges_compact = json.dumps(edges, ensure_ascii=False, separators=(",", ":"))
    p2a_prompt = PASS2A_PROMPT.format(objects=obj_txt, facets=facets_compact, behaviors=beh_txt)
    p2b_prompt = PASS2B_PROMPT.format(objects=obj_txt, edges=edges_compact, behaviors=beh_txt)

    p2a, p2b = await asyncio.gather(
        completer.complete(p2a_prompt, label="pass2a"),
        completer.complete(p2b_prompt, label="pass2b"),
    )

    raw_warnings = [
        dict(w, source_pass="pass2a")
        for w in (p2a.data.get("semantic_warnings") or [])
        if isinstance(w, Mapping)
    ] + [
        dict(w, source_pass="pass2b")
        for w in (p2b.data.get("semantic_warnings") or [])
        if isinstance(w, Mapping)
    ]
    checks = graph_checks(behaviors, edges)
    warnings = dedupe_warnings(
        raw_warnings + cycle_warnings(checks["cycles"], set(behaviors.keys())),
        set(behaviors.keys()),
    )

    passes = {
        "pass1_graph": p1.metrics,
        "pass2a_writers_dead": p2a.metrics,
        "pass2b_coupling_srp": p2b.metrics,
    }
    totals = merge_usage(list(passes.values()))
    totals["wall_latency_ms"] = round(p1.latency_ms + max(p2a.latency_ms, p2b.latency_ms), 1)
    totals["sum_latency_ms"] = round(p1.latency_ms + p2a.latency_ms + p2b.latency_ms, 1)

    return {
        "version": "dag-compiler-1",
        "level_file": level_file,
        "behaviors_sha256": behaviors_sha256(behaviors),
        "rule_hashes": rule_hashes(behaviors),
        "rule_count": len(behaviors),
        "always_on_count": sum(1 for r in rules.values() if r["always_on"]),
        "conditional_count": sum(1 for r in rules.values() if not r["always_on"]),
        "pinned_engine_keys": pinned_present,
        "rules": rules,
        "causal_edges": edges,
        "graph_checks": checks,
        "semantic_warnings": warnings,
        "warning_counts_by_kind": warning_counts(warnings),
        "observability": {
            "model": model,
            "reasoning_effort": effort,
            "passes": passes,
            "totals": totals,
        },
    }


def parse_compile_reply(text: str) -> dict[str, Any]:
    return extract_json_object(text)
