"""Durable per-session state, so a restarted or replaced server can resume any run.

One JSON file per session under <PERSISTENT_DIR>/sessions (the Render disk in production).
The game state is saved after every request that changes it and loaded back on demand.
Engine objects (GameSession, TurnOrchestrator) are rebuilt on load; only plain data is stored.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional

# Session ids are uuid4 strings (render_adapter.new_session_id). Anything else is never a file name.
_SESSION_ID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")

# GameSession attributes that are services, not state.
_SESSION_SKIP = ("level_repo", "parser")
# TurnOrchestrator fields worth keeping (log file numbering). Prompts and debug snapshots are not.
_ORCHESTRATOR_KEEP = ("_llm_turn",)
# API entry fields that are engine objects, rebuilt on load.
_ENTRY_SKIP = ("session", "orchestrator", "timeline_runner", "lockstep_runner")
# The debug turn viewer only needs recent turns; this bounds file size on long runs.
_MAX_TURN_LOG = 200

FORMAT_VERSION = 1


def valid_session_id(session_id: str) -> bool:
    return bool(_SESSION_ID_RE.match(session_id or ""))


def dump_entry(entry: Dict[str, Any]) -> Dict[str, Any]:
    """Plain-data copy of an API session entry (see core.main._get_or_create_session)."""
    data = {k: v for k, v in entry.items() if k not in _ENTRY_SKIP}
    runner = entry.get("timeline_runner")
    if runner is not None:
        data["timeline_session"] = True
        try:
            data["timeline_level"] = runner.current_room_id()
        except Exception:
            data["timeline_level"] = getattr(runner, "start_level", None)
    ls_runner = entry.get("lockstep_runner")
    if ls_runner is not None:
        data["lockstep_session"] = True
        try:
            data["lockstep_level"] = ls_runner.current_room_id()
        except Exception:
            data["lockstep_level"] = getattr(ls_runner, "start_level", None)
    log = data.get("llm_turn_log")
    if isinstance(log, list) and len(log) > _MAX_TURN_LOG:
        data["llm_turn_log"] = log[-_MAX_TURN_LOG:]
    session = entry.get("session")
    orchestrator = entry.get("orchestrator")
    return {
        "format": FORMAT_VERSION,
        "entry": data,
        "session": {k: v for k, v in vars(session).items() if k not in _SESSION_SKIP} if session else {},
        "orchestrator": {k: getattr(orchestrator, k) for k in _ORCHESTRATOR_KEEP if hasattr(orchestrator, k)},
    }


def restore_into(data: Dict[str, Any], session: Any, orchestrator: Any) -> Dict[str, Any]:
    """Load saved state into fresh engine objects. Returns the entry fields (without engine objects)."""
    for k, v in (data.get("session") or {}).items():
        if k not in _SESSION_SKIP:
            setattr(session, k, v)
    for k, v in (data.get("orchestrator") or {}).items():
        if k in _ORCHESTRATOR_KEEP:
            setattr(orchestrator, k, v)
    return dict(data.get("entry") or {})


class SessionStore:
    def __init__(self, root: Path):
        self.root = Path(root)

    def _path(self, session_id: str) -> Optional[Path]:
        if not valid_session_id(session_id):
            return None
        return self.root / f"{session_id}.json"

    def encode(self, entry: Dict[str, Any]) -> bytes:
        """Serialize on the event loop (the entry may change while a thread writes)."""
        return json.dumps(dump_entry(entry), ensure_ascii=False, default=list).encode("utf-8")

    def write(self, session_id: str, payload: bytes) -> None:
        """Atomic write: a crash mid-write leaves the previous file intact."""
        path = self._path(session_id)
        if path is None:
            return
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_bytes(payload)
        os.replace(tmp, path)

    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        path = self._path(session_id)
        if path is None or not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or data.get("format") != FORMAT_VERSION:
            return None
        return data

    def delete(self, session_id: str) -> None:
        path = self._path(session_id)
        if path is not None:
            path.unlink(missing_ok=True)

    def sweep(self, ttl_seconds: float, keep: frozenset[str] = frozenset()) -> int:
        """Delete files idle longer than the session TTL (sessions nobody came back to)."""
        if not self.root.is_dir():
            return 0
        cutoff = time.time() - ttl_seconds
        removed = 0
        for path in self.root.glob("*.json"):
            if path.stem in keep:
                continue
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                pass
        return removed
