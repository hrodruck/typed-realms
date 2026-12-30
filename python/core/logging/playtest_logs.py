"""Read-only access to playtest trajectory logs for the website admin page.

Never creates directories, never writes, and never loads game sessions.
Session ids are validated before any path join so a request cannot escape
the llm_logs root.
"""

from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

# Directory names written by llm_interactions._sanitize_for_fs (max 64).
# Persistent-world room ids look like pw-<world>-<room> and are truncated to 64.
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_TURN_OMIT = frozenset({
    "object_updates",
    "grid_delta",
    "state_before_sha",
    "state_after_sha",
})

_LOGS_ROOT_OVERRIDE: Optional[Path] = None

_CACHE_LOCK = threading.Lock()
_SUMMARY_CACHE: dict[str, "_CacheEntry"] = {}



def set_logs_root_override(path: Optional[Path]) -> None:
    """Tests only: point readers at a temp llm_logs directory."""
    global _LOGS_ROOT_OVERRIDE
    _LOGS_ROOT_OVERRIDE = Path(path) if path is not None else None
    clear_summary_cache()


def clear_summary_cache() -> None:
    with _CACHE_LOCK:
        _SUMMARY_CACHE.clear()


def get_logs_root() -> Path:
    """Return the llm_logs directory without creating it."""
    if _LOGS_ROOT_OVERRIDE is not None:
        return Path(_LOGS_ROOT_OVERRIDE)
    from core.headless.paths import LLM_LOGS_DIR

    return Path(LLM_LOGS_DIR)


def valid_session_id(session_id: str) -> bool:
    """True when session_id is a single safe path segment under llm_logs."""
    if not session_id or session_id in {".", ".."}:
        return False
    if "/" in session_id or "\\" in session_id or "\x00" in session_id:
        return False
    if ".." in session_id:
        return False
    return bool(_SESSION_ID_RE.fullmatch(session_id))


def session_dir(session_id: str) -> Optional[Path]:
    """Resolved session directory if it stays inside the logs root, else None."""
    if not valid_session_id(session_id):
        return None
    root = get_logs_root()
    try:
        root_resolved = root.resolve()
    except OSError:
        return None
    candidate = root / session_id
    try:
        resolved = candidate.resolve()
    except OSError:
        return None
    try:
        resolved.relative_to(root_resolved)
    except ValueError:
        return None
    if resolved == root_resolved:
        return None
    return resolved


def trajectory_file(session_id: str) -> Optional[Path]:
    directory = session_dir(session_id)
    if directory is None:
        return None
    return directory / "trajectory.jsonl"


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _parse_ts(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _as_str(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _as_bool_or_none(value: Any) -> Optional[bool]:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    return None


def _as_screen(value: Any) -> Optional[dict[str, Any]]:
    if not isinstance(value, dict):
        return None
    keys = (
        "viewport_width",
        "viewport_height",
        "screen_width",
        "screen_height",
        "device_pixel_ratio",
    )
    if any(k not in value for k in keys):
        return None
    return {k: value[k] for k in keys}


def _is_real_command(record: dict[str, Any]) -> bool:
    trigger = str(record.get("trigger") or "")
    if trigger == "command":
        return True
    commands = record.get("commands")
    if not isinstance(commands, list):
        return False
    for item in commands:
        if isinstance(item, dict) and str(item.get("text") or "").strip():
            return True
        if isinstance(item, str) and item.strip():
            return True
    return False


@dataclass
class SessionSummary:
    session_id: str
    participant: str = ""
    cohort: str = ""
    source: str = ""
    brief: str = ""
    consent: Optional[bool] = None
    started_at: str = ""
    last_activity_at: str = ""
    last_command_at: Optional[str] = None
    start_level: str = ""
    current_level: str = ""
    turns: int = 0
    commands: int = 0
    has_ended: bool = False
    has_won: bool = False
    has_lost: bool = False
    left: bool = False
    git_commit: str = ""
    screen: Optional[dict[str, Any]] = None

    def tagged(self) -> bool:
        return bool(self.participant.strip() or self.cohort.strip())

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "participant": self.participant,
            "cohort": self.cohort,
            "source": self.source,
            "brief": self.brief,
            "consent": self.consent,
            "started_at": self.started_at,
            "last_activity_at": self.last_activity_at,
            "last_command_at": self.last_command_at,
            "start_level": self.start_level,
            "current_level": self.current_level,
            "turns": self.turns,
            "commands": self.commands,
            "has_ended": self.has_ended,
            "has_won": self.has_won,
            "has_lost": self.has_lost,
            "left": self.left,
            "git_commit": self.git_commit,
            "screen": self.screen,
        }


@dataclass
class _CacheEntry:
    size: int
    mtime_ns: int
    offset: int
    summary: SessionSummary = field(repr=False)


def _apply_tags(summary: SessionSummary, record: dict[str, Any]) -> None:
    if not summary.participant:
        summary.participant = _as_str(record.get("participant"))
    if not summary.cohort:
        summary.cohort = _as_str(record.get("cohort"))
    if not summary.source:
        summary.source = _as_str(record.get("source"))
    if not summary.brief:
        summary.brief = _as_str(record.get("brief"))
    if summary.consent is None and "consent" in record:
        summary.consent = _as_bool_or_none(record.get("consent"))


def apply_record(summary: SessionSummary, record: dict[str, Any]) -> None:
    """Fold one trajectory record into a running session summary."""
    ts = record.get("ts")
    ts_str = ts if isinstance(ts, str) else ""
    if ts_str:
        if not summary.started_at:
            summary.started_at = ts_str
        summary.last_activity_at = ts_str

    rec_type = record.get("type")
    _apply_tags(summary, record)

    if rec_type == "session_meta":
        git_commit = record.get("git_commit")
        if git_commit:
            summary.git_commit = _as_str(git_commit)
        screen = _as_screen(record.get("screen"))
        if screen:
            summary.screen = screen
        return

    if rec_type == "screen_size":
        screen = _as_screen(record.get("screen"))
        if screen:
            summary.screen = screen
        return

    if rec_type == "lifecycle":
        if record.get("event") == "leave":
            summary.left = True
        return

    if rec_type != "turn":
        return

    summary.turns += 1
    level = _as_str(record.get("level"))
    if not summary.start_level:
        summary.start_level = level
    if level:
        summary.current_level = level
    summary.has_ended = bool(record.get("has_ended"))
    summary.has_won = bool(record.get("has_won"))
    summary.has_lost = bool(record.get("has_lost"))
    if _is_real_command(record):
        summary.commands += 1
        if ts_str:
            summary.last_command_at = ts_str


def _decode_line(raw: bytes) -> Optional[str]:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def iter_complete_lines(path: Path, start: int = 0):
    """Yield (end_offset, record_or_None) for complete JSONL lines from `start`.

    A trailing partial line is left unconsumed. Malformed lines yield None
    so the caller can skip them while still advancing the offset.
    """
    try:
        with path.open("rb") as fh:
            fh.seek(max(0, int(start)))
            offset = fh.tell()
            leftover = b""
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                data = leftover + chunk
                leftover = b""
                parts = data.split(b"\n")
                leftover = parts.pop()
                for part in parts:
                    offset += len(part) + 1
                    text = _decode_line(part).strip() if part else ""
                    if not text:
                        yield offset, None
                        continue
                    try:
                        parsed = json.loads(text)
                    except json.JSONDecodeError:
                        yield offset, None
                        continue
                    if isinstance(parsed, dict):
                        yield offset, parsed
                    else:
                        yield offset, None
    except OSError:
        return


def read_complete_lines(path: Path, start: int = 0) -> tuple[list[tuple[int, Optional[dict[str, Any]]]], int]:
    """Read complete JSONL lines from byte offset `start`.

    Returns (items, next_offset). Missing files yield ([], start).
    """
    items: list[tuple[int, Optional[dict[str, Any]]]] = []
    next_offset = start
    try:
        if not path.is_file():
            return [], start
    except OSError:
        return [], start
    for end, record in iter_complete_lines(path, start):
        items.append((end, record))
        next_offset = end
    return items, next_offset


def _stat_trajectory(path: Path) -> Optional[os.stat_result]:
    try:
        st = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    return st


def load_summary(session_id: str) -> Optional[SessionSummary]:
    """Return a cached or freshly scanned summary, or None if the session has no trajectory."""
    path = trajectory_file(session_id)
    if path is None:
        return None
    st = _stat_trajectory(path)
    if st is None:
        return None

    with _CACHE_LOCK:
        cached = _SUMMARY_CACHE.get(session_id)

    if cached is not None and cached.size == st.st_size and cached.mtime_ns == st.st_mtime_ns:
        return cached.summary

    start = 0
    if (
        cached is not None
        and st.st_size >= cached.size
        and cached.offset <= st.st_size
    ):
        summary = cached.summary
        start = cached.offset
    else:
        summary = SessionSummary(session_id=session_id)

    items, next_offset = read_complete_lines(path, start)
    for _end, record in items:
        if record is not None:
            apply_record(summary, record)

    if not summary.started_at:
        # Fall back to file times so a header-less file still lists.
        mtime = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat()
        summary.started_at = mtime
        summary.last_activity_at = mtime

    entry = _CacheEntry(
        size=st.st_size,
        mtime_ns=st.st_mtime_ns,
        offset=next_offset,
        summary=summary,
    )
    with _CACHE_LOCK:
        _SUMMARY_CACHE[session_id] = entry
    return summary


def _mtime_cutoff(hours: float) -> float:
    return datetime.now(timezone.utc).timestamp() - max(0.0, float(hours)) * 3600.0


def list_session_summaries(
    *,
    hours: float = 24,
    limit: int = 50,
    cohort: Optional[str] = None,
    include_untagged: bool = False,
) -> list[dict[str, Any]]:
    """Recent sessions, newest last_activity_at first."""
    root = get_logs_root()
    try:
        if not root.is_dir():
            return []
        names = os.listdir(root)
    except OSError:
        return []

    cutoff = _mtime_cutoff(hours)
    hours_delta = timedelta(hours=max(0.0, float(hours)))
    now = datetime.now(timezone.utc)
    cohort_filter = (cohort or "").strip()
    cap = max(1, min(int(limit), 500))

    candidates: list[tuple[float, str, Path]] = []
    for name in names:
        if not valid_session_id(name):
            continue
        directory = root / name
        try:
            if not directory.is_dir():
                continue
        except OSError:
            continue
        path = directory / "trajectory.jsonl"
        st = _stat_trajectory(path)
        if st is None:
            continue
        if st.st_mtime < cutoff:
            continue
        candidates.append((st.st_mtime, name, path))

    summaries: list[SessionSummary] = []
    for _mtime, name, _path in candidates:
        summary = load_summary(name)
        if summary is None:
            continue
        last = _parse_ts(summary.last_activity_at)
        if last is not None and now - last > hours_delta:
            continue
        if last is None:
            # Keep mtime-qualified rows whose timestamps could not be parsed.
            pass
        if cohort_filter and summary.cohort != cohort_filter:
            continue
        if not include_untagged and not summary.tagged():
            continue
        summaries.append(summary)

    def sort_key(item: SessionSummary) -> tuple[str, str]:
        return (item.last_activity_at or "", item.session_id)

    summaries.sort(key=sort_key, reverse=True)
    return [item.as_dict() for item in summaries[:cap]]


def public_record(record: dict[str, Any]) -> Optional[dict[str, Any]]:
    """Return the website-facing copy of a trajectory record, or None to omit it."""
    rec_type = record.get("type")
    if rec_type == "lifecycle" and record.get("event") == "presence":
        return None
    out = dict(record)
    if rec_type == "session_meta":
        out.pop("level_hashes", None)
        return out
    if rec_type == "turn":
        for key in _TURN_OMIT:
            out.pop(key, None)
        latency = out.get("latency_ms", None)
        if isinstance(latency, bool) or not isinstance(latency, (int, float)):
            out["latency_ms"] = None
        else:
            out["latency_ms"] = latency
        return out
    return out


def encode_cursor(offset: int) -> str:
    import base64

    payload = json.dumps({"v": 1, "o": int(offset)}, separators=(",", ":")).encode("ascii")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(cursor: Optional[str]) -> Optional[int]:
    """Return the byte offset, 0 for empty cursor, or None if the cursor is invalid."""
    if cursor is None or cursor == "":
        return 0
    import base64

    padded = cursor + ("=" * ((4 - len(cursor) % 4) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("ascii"))
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("v") != 1:
        return None
    offset = data.get("o")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        return None
    return offset


def read_events(
    session_id: str,
    *,
    cursor: Optional[str] = None,
    limit: int = 500,
) -> Optional[dict[str, Any]]:
    """Return a page of public records, or None when the session is unknown."""
    path = trajectory_file(session_id)
    if path is None or _stat_trajectory(path) is None:
        return None
    offset = decode_cursor(cursor)
    if offset is None:
        raise ValueError("invalid cursor")
    cap = max(1, min(int(limit), 2000))

    records: list[dict[str, Any]] = []
    next_offset = offset
    has_more = False
    filled = False
    for end, raw in iter_complete_lines(path, offset):
        public = public_record(raw) if raw is not None else None
        if not filled:
            next_offset = end
            if public is None:
                continue
            records.append(public)
            if len(records) >= cap:
                filled = True
            continue
        if public is not None:
            has_more = True
            break

    return {
        "session_id": session_id,
        "records": records,
        "cursor": encode_cursor(next_offset),
        "has_more": has_more,
    }


