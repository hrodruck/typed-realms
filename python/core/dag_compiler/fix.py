"""Fix pass: rewrite free-text Behaviors to resolve compile/lint warnings."""

from __future__ import annotations

import json
from typing import Any, Mapping

from .client import JsonCompleter
from .compile import format_behaviors, format_objects
from .prompts import FIX_PROMPT
from .validate import behaviors_diff, behaviors_from_fix_payload


def warnings_for_fix(artifact: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Semantic warnings plus deterministic cycles already merged into the artifact."""
    warnings = artifact.get("semantic_warnings") or []
    return [dict(w) for w in warnings if isinstance(w, Mapping)]


async def fix_behaviors(
    *,
    behaviors: Mapping[str, str],
    objects: Mapping[str, Any] | None,
    warnings: list[Mapping[str, Any]],
    completer: JsonCompleter,
) -> dict[str, Any]:
    prompt = FIX_PROMPT.format(
        warnings=json.dumps(list(warnings), ensure_ascii=False, indent=2),
        objects=format_objects(objects),
        behaviors=format_behaviors(behaviors),
    )
    completion = await completer.complete(prompt, label="fix")
    updated = behaviors_from_fix_payload(completion.data)
    diff = behaviors_diff(behaviors, updated)
    return {
        "behaviors": updated,
        "diff": diff,
        "raw": completion.data,
        "metrics": completion.metrics,
        "warning_count": len(warnings),
    }
