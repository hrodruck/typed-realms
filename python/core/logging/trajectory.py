"""Gated playtest trajectory telemetry (off by default).

Enabled only when PLAYTEST_TELEMETRY is set to a truthy value
("1", "true", "yes", "on", case-insensitive).

When enabled, appends structured JSONL records to
<llm_logs_base>/<session_id>/trajectory.jsonl (same root as
core.logging.llm_interactions). Never logs real names or IPs — only
anonymous participant/cohort tags and seat labels.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .llm_interactions import get_session_log_dir

PLAYTEST_TAG_KEYS = ("source", "participant", "cohort", "consent", "brief")
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def is_telemetry_enabled() -> bool:
    """Return True only when PLAYTEST_TELEMETRY is explicitly enabled."""
    return os.environ.get("PLAYTEST_TELEMETRY", "").strip().lower() in _TRUTHY


def trajectory_path(session_id: str) -> Path:
    """Path to the per-session trajectory JSONL file."""
    return get_session_log_dir(session_id or "unknown") / "trajectory.jsonl"


def extract_playtest_tags(entry: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """Return normalized session-level playtest tags (all keys present, default None)."""
    raw = (entry or {}).get("playtest_tags") if isinstance(entry, Mapping) else None
    src = raw if isinstance(raw, Mapping) else {}
    return {k: src.get(k) for k in PLAYTEST_TAG_KEYS}


def anonymous_member_label(entry: Optional[Mapping[str, Any]], member_id: Optional[str]) -> Optional[str]:
    """Map a member_id to an anonymous seat label ('Player 1', 'Player 2', ...) without logging real names."""
    if not member_id or not isinstance(entry, Mapping):
        return None
    members = entry.get("members") or []
    for idx, m in enumerate(members):
        if isinstance(m, Mapping) and m.get("member_id") == member_id:
            return f"Player {idx + 1}"
    return "Player"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append_jsonl(session_id: str, record: Mapping[str, Any]) -> None:
    path = trajectory_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line)


def log_turn_trajectory(
    session_id: str,
    *,
    entry: Optional[Mapping[str, Any]],
    turn: int,
    level: str,
    trigger: str,
    window_ms: Optional[int],
    reaction_ms: Optional[int],
    timed_out: bool,
    commands: Sequence[Mapping[str, Any]],
    state_before_sha: Optional[str],
    state_after_sha: Optional[str],
    reasoning: str,
    player_view: str,
    object_updates: Mapping[str, Any],
    grid_delta: Mapping[str, Any],
    has_ended: bool,
    has_won: bool,
    has_lost: bool,
) -> None:
    """Append one per-tick trajectory record if PLAYTEST_TELEMETRY is enabled."""
    if not is_telemetry_enabled():
        return
    try:
        tags = extract_playtest_tags(entry)
        record: dict[str, Any] = {
            "type": "turn",
            "ts": _utc_now_iso(),
            "session_id": session_id,
            "participant": tags["participant"],
            "cohort": tags["cohort"],
            "source": tags["source"],
            "consent": tags["consent"],
            "brief": tags["brief"],
            "turn": int(turn),
            "level": level or "",
            "trigger": trigger or "",
            "window_ms": window_ms,
            "reaction_ms": reaction_ms,
            "timed_out": bool(timed_out),
            "commands": [dict(c) for c in commands],
            "state_before_sha": state_before_sha,
            "state_after_sha": state_after_sha,
            "reasoning": reasoning or "",
            "player_view": player_view or "",
            "object_updates": dict(object_updates or {}),
            "grid_delta": dict(grid_delta or {}),
            "has_ended": bool(has_ended),
            "has_won": bool(has_won),
            "has_lost": bool(has_lost),
            "companion": None,
        }
        _append_jsonl(session_id, record)
    except Exception:
        return


def log_lifecycle_event(
    session_id: str,
    *,
    event: str,
    turn: int,
    entry: Optional[Mapping[str, Any]] = None,
    member: Optional[str] = None,
) -> None:
    """Append one lifecycle/drop-off event if PLAYTEST_TELEMETRY is enabled."""
    if not is_telemetry_enabled():
        return
    try:
        tags = extract_playtest_tags(entry)
        record: dict[str, Any] = {
            "type": "lifecycle",
            "event": event,
            "ts": _utc_now_iso(),
            "session_id": session_id,
            "turn": int(turn),
            "member": member,
            "participant": tags["participant"],
            "cohort": tags["cohort"],
            "source": tags["source"],
            "consent": tags["consent"],
            "brief": tags["brief"],
        }
        _append_jsonl(session_id, record)
    except Exception:
        return
