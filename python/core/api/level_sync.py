"""Register a client level library into a session (POST /sessions/{id}/levels/sync).

Shared by the API and the headless runner, so "Play from start" runs the same way in both.
Only structural checks run here (no moderation), as before.
"""

from __future__ import annotations

from typing import Any, Mapping

from core.engine import GameSession

from .behaviors_validation import validate_behaviors_dict
from .level_validation import validate_level_structure
from .models import LevelApplyRequest


def level_record(body: LevelApplyRequest, behaviors: dict) -> dict[str, Any]:
    """The level dict stored by register, sync, and apply.

    Glossary and RuleContracts travel with the level. An older client that
    omits them stores empty objects. The live-clock keys travel too, or applying a
    live-clock realm from the editor would turn its clock off.
    """
    record = {
        "level_name": body.level_name,
        "Behaviors": behaviors,
        "Objects": body.Objects,
        "Grid": body.Grid,
        "InitialMessage": body.InitialMessage,
        "PlayerInstructions": body.PlayerInstructions,
        "Entrypoint": body.Entrypoint,
        "Glossary": body.Glossary or {},
        "RuleContracts": body.RuleContracts or {},
    }
    # Clock keys, SpriteStyle and the hotkey key only when the realm sets them, or an editor save would drop them.
    for key in (
        "LiveClock", "MaxTicks", "Recompute", "EachVisit", "SpriteStyle",
        "StarterChants", "Hotkeys", "LLM", "TickArrival", "TickSpeculate",
    ):
        value = getattr(body, key, None)
        if value is not None:
            record[key] = value
    return record


def register_library_levels(
    session: GameSession,
    levels: Mapping[str, Any] | None,
) -> tuple[list[str], list[str]]:
    """Register each valid library level in the session overlay; return (registered, failed)."""
    registered: list[str] = []
    failed: list[str] = []
    for raw_name, raw_data in (levels or {}).items():
        name = GameSession.normalize_level_stem(str(raw_name))
        if not name:
            failed.append(str(raw_name))
            continue
        payload = dict(raw_data) if isinstance(raw_data, dict) else {}
        payload.pop("PersistentWorld", None)
        payload.pop("persistent_world", None)
        payload.setdefault("level_name", name)
        try:
            req = LevelApplyRequest.model_validate(payload)
            validate_level_structure(req, require_name=True)
            normalized_behaviors = validate_behaviors_dict(req.Behaviors or {})
            ok = session.register_level(name, level_record(req, normalized_behaviors), trigger="sync")
            if ok:
                registered.append(name)
            else:
                failed.append(name)
        except Exception:
            failed.append(name)
    return registered, failed