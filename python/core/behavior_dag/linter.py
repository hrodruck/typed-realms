"""Deterministic, non-blocking Behavior DAG linter."""

from __future__ import annotations

import re
from typing import Any, Mapping

from .config import blast_radius_limit
from .dag import blast_radius, find_cycles

_CAMEL = re.compile(r"\b[A-Z][A-Za-z0-9]*(?:[A-Z][A-Za-z0-9]*)+\b")
_ENGINE_NAMES = frozenset({
    "PlayerBody", "Inventory", "PlayerView", "RandomData", "GridDelta",
    "OptionalObjectUpdates", "EndingStatus", "HasEnded", "HasWon", "HasLost",
    "NewLevel", "PersistencyKeys", "MessageToNewLevel", "ObjectNames",
    "ActionValidity", "TwoActions", "OneAction", "NoWaiting", "TypingWindow",
    "HiddenStaysHidden", "SplitObjects", "OtherCharacters", "AreaEffects",
    "RangedActions", "RandomSystem", "LossCondition", "TextStyle",
    "LiveClock", "EachVisit", "SpriteStyle", "StarterChants",
    "Chebyshev", "Manhattan", "RigidBody", "JSON", "HTML", "ObjectKey",
    "Godot", "NPC",
})


def _norm_facet(label: str) -> str:
    return " ".join(str(label or "").strip().lower().split())


def _object_names(objects: Mapping[str, Any] | None) -> set[str]:
    if not isinstance(objects, Mapping):
        return set()
    return {str(name) for name in objects.keys()}


def _hidden_present(objects: Mapping[str, Any] | None) -> bool:
    if not isinstance(objects, Mapping):
        return False
    for obj in objects.values():
        if not isinstance(obj, Mapping):
            continue
        state = str(obj.get("state", "")).lower()
        if "hidden" in state:
            return True
        z_index = obj.get("z_index")
        if isinstance(z_index, int) and 1 <= z_index <= 9:
            return True
    return False


def lint_compiled(
    compiled: Mapping[str, Any] | None,
    behaviors: Mapping[str, str],
    objects: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return warning records. Never raises; missing compile data skips graph checks."""
    warnings: list[dict[str, Any]] = []
    rules_meta: Mapping[str, Any] = {}
    edges: list[Mapping[str, Any]] = []
    if isinstance(compiled, Mapping):
        raw_rules = compiled.get("rules")
        if isinstance(raw_rules, Mapping):
            rules_meta = raw_rules
        raw_edges = compiled.get("causal_edges")
        if isinstance(raw_edges, list):
            edges = [e for e in raw_edges if isinstance(e, Mapping)]

    writers: dict[str, list[str]] = {}
    for key, meta in rules_meta.items():
        if not isinstance(meta, Mapping):
            continue
        writes = meta.get("writes") or []
        if not isinstance(writes, list):
            continue
        for facet in writes:
            label = _norm_facet(str(facet))
            if label:
                writers.setdefault(label, []).append(str(key))
    for facet, keys in sorted(writers.items()):
        unique = list(dict.fromkeys(keys))
        if len(unique) >= 2:
            warnings.append({
                "kind": "multi_writer",
                "facet": facet,
                "rules": unique,
                "message": f"Facet '{facet}' is written by {', '.join(unique)}",
            })

    for cycle in find_cycles(edges):
        warnings.append({
            "kind": "causal_cycle",
            "cycle": cycle,
            "message": "Causal cycle: " + " -> ".join(cycle),
        })

    limit = blast_radius_limit()
    for key in behaviors:
        radius = blast_radius(key, edges)
        if radius >= limit:
            warnings.append({
                "kind": "blast_radius",
                "rule": key,
                "radius": radius,
                "message": f"Rule {key} can trigger {radius} other rules",
            })

    names = _object_names(objects)
    hidden = _hidden_present(objects)
    known = names | set(behaviors) | _ENGINE_NAMES
    for key, text in behaviors.items():
        if key == "HiddenStaysHidden" and not hidden:
            warnings.append({
                "kind": "dead_rule",
                "rule": key,
                "message": f"Rule {key} talks about hidden objects, but this scene has none",
            })
            continue
        mentioned = set(_CAMEL.findall(str(text or "")))
        missing = sorted(token for token in mentioned if token not in known)
        if missing:
            warnings.append({
                "kind": "dead_rule",
                "rule": key,
                "missing": missing,
                "message": f"Rule {key} refers to concepts absent from Objects: {', '.join(missing)}",
            })
    return warnings


def lint_warnings_for_validate(
    compiled: Mapping[str, Any] | None,
    behaviors: Mapping[str, str],
    objects: Mapping[str, Any] | None = None,
) -> list[str]:
    return [str(item.get("message") or item) for item in lint_compiled(compiled, behaviors, objects)]
