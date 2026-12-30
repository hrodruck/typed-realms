"""Best-effort playtest records for failed game-turn model calls.

Failures never reached trajectory.jsonl: the orchestrator logged them only to
interactions.log and then raised, or (on arrival) fell back without a turn row.
This module writes a separate per-session model_errors.jsonl so existing
trajectory consumers stay unchanged. The playtest logs API merges the two files.

Every public function swallows its own errors. A logging failure must never
break or slow a turn.
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from .trajectory import (
    extract_playtest_tags,
    is_telemetry_enabled,
    log_session_meta,
    trajectory_path,
)

_THROTTLE_SEC = 60.0
_MESSAGE_MAX = 300
_LOCK = threading.Lock()
_LAST_WRITTEN: dict[str, tuple[float, str]] = {}

_SECRET_RE = re.compile(
    r"(?i)("
    r"bearer\s+[A-Za-z0-9._\-+=/]+|"
    r"(?:api[_-]?key|authorization|x-api-key|token|secret|password)\s*[:=]\s*\S+|"
    r"sk-[A-Za-z0-9]{8,}"
    r")"
)


def errors_path(session_id: str) -> Path:
    return trajectory_path(session_id).with_name("model_errors.jsonl")


def status_path(session_id: str) -> Path:
    return trajectory_path(session_id).with_name("playtest_status.json")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def sanitize_message(text: Any) -> str:
    raw = "" if text is None else str(text)
    cleaned = _SECRET_RE.sub("[redacted]", raw)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if len(cleaned) > _MESSAGE_MAX:
        cleaned = cleaned[: _MESSAGE_MAX - 1].rstrip() + "…"
    return cleaned or "Model call failed"


def classify_model_error(exc: BaseException | None = None, *, parse_failed: bool = False) -> dict[str, Any]:
    """Return status/kind/message/attempt for a failed model call. Never includes secrets."""
    if parse_failed:
        return {
            "status": None,
            "kind": "bad_response",
            "message": "Model response could not be read",
            "attempt": None,
        }
    status: Optional[int] = None
    attempt: Optional[int] = None
    kind = "other"
    message = "Model call failed"
    if exc is not None:
        response = getattr(exc, "response", None)
        code = getattr(response, "status_code", None)
        if isinstance(code, int):
            status = code
        name = type(exc).__name__
        text = str(exc) or name
        lower = text.lower()
        if status == 402 or "payment required" in lower:
            kind = "payment_required"
            message = "Model provider returned HTTP 402 Payment Required"
            status = status or 402
        elif status == 429 or "rate limit" in lower:
            kind = "rate_limited"
            message = "Model provider returned HTTP 429 Too Many Requests"
            status = status or 429
        elif status in (401, 403) or "unauthorized" in lower or "invalid api key" in lower:
            kind = "auth"
            message = f"Model provider rejected the request (HTTP {status or 401})"
        elif status is not None and status >= 500:
            kind = "server_error"
            message = f"Model provider returned HTTP {status}"
        elif status is not None and status >= 400:
            kind = "other"
            message = f"Model provider returned HTTP {status}"
        elif "timeout" in name.lower() or "timed out" in lower:
            kind = "timeout"
            message = "Model call timed out"
        elif any(token in name.lower() for token in ("connect", "network", "readerror", "writeerror")):
            kind = "connection"
            message = "Could not connect to the model provider"
        elif "parse" in lower or "could not extract" in lower or "could not be read" in lower:
            kind = "bad_response"
            message = "Model response could not be read"
        elif "402" in text:
            kind = "payment_required"
            message = "Model provider returned HTTP 402 Payment Required"
            status = status or 402
        elif "429" in text:
            kind = "rate_limited"
            message = "Model provider returned HTTP 429 Too Many Requests"
            status = status or 429
        else:
            kind = "other"
            message = sanitize_message(f"{name}: {text}")
        attempt_attr = getattr(exc, "attempt", None)
        if isinstance(attempt_attr, int) and attempt_attr > 0:
            attempt = attempt_attr
    return {
        "status": status,
        "kind": kind,
        "message": sanitize_message(message),
        "attempt": attempt,
    }


def _read_status(session_id: str) -> dict[str, Any]:
    path = status_path(session_id)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_status(session_id: str, update: Mapping[str, Any]) -> None:
    path = status_path(session_id)
    current = _read_status(session_id)
    current.update(dict(update))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(current, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def note_attempt(session_id: str, *, entry: Optional[Mapping[str, Any]] = None) -> None:
    """Record that a start or player command was submitted, success or fail."""
    if not is_telemetry_enabled():
        return
    try:
        log_session_meta(session_id, entry=entry)
        _write_status(session_id, {"last_attempt_at": _utc_now_iso()})
    except Exception:
        return


def log_model_error(
    session_id: str,
    *,
    entry: Optional[Mapping[str, Any]] = None,
    turn: Optional[int] = None,
    level: str = "",
    trigger: str = "",
    commands: Optional[Sequence[Mapping[str, Any]]] = None,
    queued_input: Optional[str] = None,
    exc: BaseException | None = None,
    parse_failed: bool = False,
    status: Optional[int] = None,
    kind: Optional[str] = None,
    message: Optional[str] = None,
    attempt: Optional[int] = None,
) -> None:
    """Append one model_error row if telemetry is on. Never raises."""
    if not is_telemetry_enabled():
        return
    try:
        log_session_meta(session_id, entry=entry)
        classified = classify_model_error(exc, parse_failed=parse_failed)
        if exc is None and not parse_failed and message:
            classified = classify_model_error(Exception(str(message)))
        if status is not None:
            classified["status"] = status
        if kind:
            classified["kind"] = kind
        if message:
            classified["message"] = sanitize_message(classified.get("message") or message)
        if attempt is not None:
            classified["attempt"] = attempt
        now = _utc_now_iso()
        tags = extract_playtest_tags(entry)
        record = {
            "type": "model_error",
            "ts": now,
            "session_id": session_id,
            "participant": tags["participant"],
            "cohort": tags["cohort"],
            "source": tags["source"],
            "consent": tags["consent"],
            "brief": tags["brief"],
            "turn": None if turn is None else int(turn),
            "level": level or "",
            "trigger": trigger or "",
            "commands": [
                {"member": str(c.get("member") or ""), "text": str(c.get("text") or "")}
                for c in (commands or [])
                if isinstance(c, Mapping)
            ],
            "queued_input": queued_input if queued_input else None,
            "status": classified["status"],
            "kind": classified["kind"],
            "message": classified["message"],
            "attempt": classified["attempt"],
        }
        key = f"{record['kind']}|{record['status']}|{record['message']}"
        mono = time.monotonic()
        write_row = True
        with _LOCK:
            prev = _LAST_WRITTEN.get(session_id)
            if prev is not None and prev[1] == key and (mono - prev[0]) < _THROTTLE_SEC:
                write_row = False
            elif write_row:
                _LAST_WRITTEN[session_id] = (mono, key)
        status_update = {
            "last_attempt_at": now,
            "last_error_at": now,
            "last_error": {
                "status": record["status"],
                "kind": record["kind"],
                "message": record["message"],
            },
            "failing": True,
        }
        if write_row:
            path = errors_path(session_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            prev_count = _read_status(session_id).get("errors")
            status_update["errors"] = int(prev_count or 0) + 1
        _write_status(session_id, status_update)
    except Exception:
        return


def note_success(session_id: str) -> None:
    """Mark the latest model outcome as a successful turn."""
    if not is_telemetry_enabled():
        return
    try:
        _write_status(session_id, {"failing": False, "last_success_at": _utc_now_iso()})
    except Exception:
        return


def reset_error_throttle() -> None:
    """Tests only."""
    with _LOCK:
        _LAST_WRITTEN.clear()
