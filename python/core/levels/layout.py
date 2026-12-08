"""Per-visit layout keys: the level key "EachVisit" (see GameSession.load_level and the orchestrator).

EachVisit = {
  "Reset": true,                    # a return visit loads the level fresh instead of restoring the saved room
}
"""

from __future__ import annotations

from typing import Any, Mapping, Optional


def resets_on_visit(level: Optional[Mapping[str, Any]]) -> bool:
    spec = (level or {}).get("EachVisit")
    return bool(isinstance(spec, Mapping) and spec.get("Reset"))

