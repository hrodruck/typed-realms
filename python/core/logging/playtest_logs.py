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


def errors_file(session_id: str) -> Optional[Path]:
    directory = session_dir(session_id)
    if directory is None:
        return None
    return directory / "model_errors.jsonl"


def status_file(session_id: str) -> Optional[Path]:
    directory = session_dir(session_id)
    if directory is None:
        return None
    return directory / "playtest_status.json"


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
    errors: int = 0
    last_error_at: Optional[str] = None
    last_error: Optional[dict[str, Any]] = None
    failing: bool = False
    last_attempt_at: Optional[str] = None
    last_success_at: Optional[str] = None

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
            "errors": self.errors,
            "last_error_at": self.last_error_at,
            "last_error": self.last_error,
            "failing": self.failing,
            "last_attempt_at": self.last_attempt_at,
        }


@dataclass
class _CacheEntry:
    size: int
    mtime_ns: int
    offset: int
    summary: SessionSummary = field(repr=False)
    err_size: int = 0
    err_mtime_ns: int = 0
    err_offset: int = 0
    status_mtime_ns: int = 0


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

    if rec_type == "model_error":
        summary.errors += 1
        summary.last_error_at = ts_str or summary.last_error_at
        summary.last_error = {
            "status": record.get("status") if isinstance(record.get("status"), int) else None,
            "kind": _as_str(record.get("kind")) or "other",
            "message": _as_str(record.get("message")),
        }
        summary.failing = True
        if ts_str:
            summary.last_attempt_at = ts_str
        level = _as_str(record.get("level"))
        if level:
            if not summary.start_level:
                summary.start_level = level
            if not summary.current_level:
                summary.current_level = level
        return

    if rec_type != "turn":
        return

    summary.failing = False
    summary.last_success_at = ts_str or summary.last_success_at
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
            summary.last_attempt_at = ts_str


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


def _apply_status_file(summary: SessionSummary, session_id: str) -> int:
    path = status_file(session_id)
    if path is None:
        return 0
    st = _stat_trajectory(path)
    if st is None:
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return st.st_mtime_ns
    if not isinstance(data, dict):
        return st.st_mtime_ns
    attempt = data.get("last_attempt_at")
    if isinstance(attempt, str) and attempt:
        if not summary.last_attempt_at or attempt > summary.last_attempt_at:
            summary.last_attempt_at = attempt
        if not summary.last_activity_at or attempt > summary.last_activity_at:
            summary.last_activity_at = attempt
    err_at = data.get("last_error_at")
    if isinstance(err_at, str) and err_at:
        if not summary.last_error_at or err_at > summary.last_error_at:
            summary.last_error_at = err_at
        if not summary.last_activity_at or err_at > summary.last_activity_at:
            summary.last_activity_at = err_at
    last_error = data.get("last_error")
    if isinstance(last_error, dict) and summary.last_error is None:
        summary.last_error = {
            "status": last_error.get("status") if isinstance(last_error.get("status"), int) else None,
            "kind": _as_str(last_error.get("kind")) or "other",
            "message": _as_str(last_error.get("message")),
        }
    if data.get("failing") is True:
        success = data.get("last_success_at")
        if not (isinstance(success, str) and summary.last_error_at and success > summary.last_error_at):
            summary.failing = True
    elif data.get("failing") is False:
        summary.failing = False
    return st.st_mtime_ns


def load_summary(session_id: str) -> Optional[SessionSummary]:
    """Return a cached or freshly scanned summary, or None if the session has no logs."""
    path = trajectory_file(session_id)
    err_path = errors_file(session_id)
    if path is None or err_path is None:
        return None
    st = _stat_trajectory(path)
    err_st = _stat_trajectory(err_path)
    if st is None and err_st is None:
        return None
    status_path = status_file(session_id)
    status_st = _stat_trajectory(status_path) if status_path is not None else None

    traj_size = st.st_size if st is not None else 0
    traj_mtime = st.st_mtime_ns if st is not None else 0
    err_size = err_st.st_size if err_st is not None else 0
    err_mtime = err_st.st_mtime_ns if err_st is not None else 0
    status_mtime = status_st.st_mtime_ns if status_st is not None else 0

    with _CACHE_LOCK:
        cached = _SUMMARY_CACHE.get(session_id)

    if (
        cached is not None
        and cached.size == traj_size
        and cached.mtime_ns == traj_mtime
        and cached.err_size == err_size
        and cached.err_mtime_ns == err_mtime
        and cached.status_mtime_ns == status_mtime
    ):
        return cached.summary

    rebuild = (
        cached is None
        or traj_size < cached.size
        or err_size < cached.err_size
        or cached.offset > traj_size
        or cached.err_offset > err_size
    )
    if rebuild:
        summary = SessionSummary(session_id=session_id)
        start = 0
        err_start = 0
    else:
        summary = cached.summary
        start = cached.offset
        err_start = cached.err_offset

    next_offset = start
    if st is not None:
        items, next_offset = read_complete_lines(path, start)
        for _end, record in items:
            if record is not None:
                apply_record(summary, record)

    err_next = err_start
    if err_st is not None:
        err_items, err_next = read_complete_lines(err_path, err_start)
        for _end, record in err_items:
            if record is not None:
                apply_record(summary, record)

    status_mtime = _apply_status_file(summary, session_id) or status_mtime
    if summary.last_error_at and (
        not summary.last_success_at or summary.last_error_at > summary.last_success_at
    ):
        summary.failing = True
    elif summary.last_success_at:
        summary.failing = False

    if not summary.started_at:
        mtime_src = st or err_st
        mtime = datetime.fromtimestamp(mtime_src.st_mtime, tz=timezone.utc).isoformat()
        summary.started_at = mtime
        summary.last_activity_at = summary.last_activity_at or mtime

    entry = _CacheEntry(
        size=traj_size,
        mtime_ns=traj_mtime,
        offset=next_offset,
        err_size=err_size,
        err_mtime_ns=err_mtime,
        err_offset=err_next,
        status_mtime_ns=status_mtime,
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
        err_path = directory / "model_errors.jsonl"
        status_path = directory / "playtest_status.json"
        st = _stat_trajectory(path)
        err_st = _stat_trajectory(err_path)
        status_st = _stat_trajectory(status_path)
        if st is None and err_st is None:
            continue
        latest = max(
            st.st_mtime if st is not None else 0.0,
            err_st.st_mtime if err_st is not None else 0.0,
            status_st.st_mtime if status_st is not None else 0.0,
        )
        if latest < cutoff:
            continue
        candidates.append((latest, name, path))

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
    if rec_type == "model_error":
        return {
            "type": "model_error",
            "ts": out.get("ts"),
            "turn": out.get("turn"),
            "level": _as_str(out.get("level")),
            "trigger": _as_str(out.get("trigger")),
            "commands": out.get("commands") if isinstance(out.get("commands"), list) else [],
            "queued_input": out.get("queued_input"),
            "status": out.get("status") if isinstance(out.get("status"), int) else None,
            "kind": _as_str(out.get("kind")) or "other",
            "message": _as_str(out.get("message")),
            "attempt": out.get("attempt") if isinstance(out.get("attempt"), int) else None,
        }
    return out


def encode_cursor(traj_offset: int, err_offset: int = 0) -> str:
    import base64

    payload = json.dumps(
        {"v": 2, "t": int(traj_offset), "e": int(err_offset)},
        separators=(",", ":"),
    ).encode("ascii")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(cursor: Optional[str]) -> Optional[tuple[int, int]]:
    """Return (trajectory_offset, error_offset), (0, 0) for empty, or None if invalid."""
    if cursor is None or cursor == "":
        return (0, 0)
    import base64

    padded = cursor + ("=" * ((4 - len(cursor) % 4) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        data = json.loads(raw.decode("ascii"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    version = data.get("v")
    if version == 1:
        offset = data.get("o")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            return None
        return (offset, 0)
    if version != 2:
        return None
    traj = data.get("t")
    err = data.get("e")
    if isinstance(traj, bool) or not isinstance(traj, int) or traj < 0:
        return None
    if isinstance(err, bool) or not isinstance(err, int) or err < 0:
        return None
    return (traj, err)


def read_events(
    session_id: str,
    *,
    cursor: Optional[str] = None,
    limit: int = 500,
) -> Optional[dict[str, Any]]:
    """Return a page of public records, or None when the session is unknown."""
    path = trajectory_file(session_id)
    err_path = errors_file(session_id)
    if path is None or err_path is None:
        return None
    if _stat_trajectory(path) is None and _stat_trajectory(err_path) is None:
        return None
    decoded = decode_cursor(cursor)
    if decoded is None:
        raise ValueError("invalid cursor")
    traj_offset, err_offset = decoded
    cap = max(1, min(int(limit), 2000))

    traj_items = list(iter_complete_lines(path, traj_offset)) if _stat_trajectory(path) is not None else []
    err_items = list(iter_complete_lines(err_path, err_offset)) if _stat_trajectory(err_path) is not None else []

    def _ts(raw: Optional[dict[str, Any]]) -> str:
        if isinstance(raw, dict) and isinstance(raw.get("ts"), str):
            return raw["ts"]
        return ""

    # Keep trajectory file order. Insert error rows when their timestamp is earlier.
    merged: list[tuple[str, int, Optional[dict[str, Any]]]] = []
    ti = 0
    ei = 0
    while ti < len(traj_items) or ei < len(err_items):
        take_err = False
        if ei < len(err_items) and ti < len(traj_items):
            err_ts = _ts(err_items[ei][1])
            traj_ts = _ts(traj_items[ti][1])
            take_err = bool(err_ts and traj_ts and err_ts < traj_ts)
        elif ei < len(err_items):
            take_err = True
        if take_err:
            end, raw = err_items[ei]
            ei += 1
            merged.append(("e", end, raw))
        else:
            end, raw = traj_items[ti]
            ti += 1
            merged.append(("t", end, raw))

    records: list[dict[str, Any]] = []
    next_traj = traj_offset
    next_err = err_offset
    has_more = False
    filled = False
    for source, end, raw in merged:
        public = public_record(raw) if raw is not None else None
        if not filled:
            if source == "t":
                next_traj = end
            else:
                next_err = end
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
        "cursor": encode_cursor(next_traj, next_err),
        "has_more": has_more,
    }


