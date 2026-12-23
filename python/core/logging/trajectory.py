"""Gated playtest trajectory telemetry (off by default).

Enabled only when PLAYTEST_TELEMETRY is set to a truthy value
("1", "true", "yes", "on", case-insensitive).

When enabled, appends structured JSONL records to
<llm_logs_base>/<session_id>/trajectory.jsonl (same root as
core.logging.llm_interactions). Never logs real names or IPs — only
anonymous participant/cohort tags and seat labels.

The first record of a session is a type "session_meta" header with git,
level-file, and non-secret runtime provenance. Turn rows keep every
existing field and add queued_input for chain / queued-step ticks.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlparse, urlunparse

from .llm_interactions import get_session_log_dir

PLAYTEST_TAG_KEYS = ("source", "participant", "cohort", "consent", "brief")
_TRUTHY = frozenset({"1", "true", "yes", "on"})

# Name fragments that mark credentials. Case-insensitive substring match.
_SECRET_NAME_MARKERS = (
    "KEY",
    "SECRET",
    "TOKEN",
    "PASSWORD",
    "PASS",
    "CREDENTIAL",
    "AUTH",
    "PRIVATE",
)

# Non-secret runtime knobs that affect LLM / tick / simulation behaviour.
_RUNTIME_ENV_PREFIXES = (
    "LLM_",
    "CEREBRAS_",
    "CELERIS_",
    "OPEN_ROUTER_",
    "OPENROUTER_",
    "XAI_",
    "ANTHROPIC_",
    "OPENAI_",
    "MERCURY_",
    "TICK_",
    "PLAYTEST_",
    "LIVE_CLOCK",
)
_RUNTIME_ENV_EXACT = frozenset({
    "LLM_PROVIDER",
    "STARTING_LEVEL",
    "TICK_ROUTER",
    "TICK_CHAIN",
    "TICK_CHAIN_MAX",
    "TICK_REACTION_MS",
    "TICK_BACKGROUND",
    "TICK_SPECULATE",
    "TICK_REASONING_SECTION",
})

_CACHE_LOCK = threading.Lock()
_GIT_COMMIT: Optional[str] = None
_GIT_BRANCH: Optional[str] = None
_GIT_RESOLVED = False
_LEVEL_HASHES: Optional[dict[str, str]] = None
_SESSION_META_WRITTEN: set[str] = set()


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


def reset_provenance_cache() -> None:
    """Clear process-level provenance caches (tests only)."""
    global _GIT_COMMIT, _GIT_BRANCH, _GIT_RESOLVED, _LEVEL_HASHES
    with _CACHE_LOCK:
        _GIT_COMMIT = None
        _GIT_BRANCH = None
        _GIT_RESOLVED = False
        _LEVEL_HASHES = None
        _SESSION_META_WRITTEN.clear()


def is_secret_env_name(name: str) -> bool:
    """True when an env var name looks like a credential and must never be logged."""
    upper = (name or "").upper()
    return any(marker in upper for marker in _SECRET_NAME_MARKERS)


def sanitize_env_value(value: str) -> str:
    """Strip userinfo from URL-shaped values so credentials in netloc never land in logs."""
    text = "" if value is None else str(value)
    if "://" not in text:
        return text
    try:
        parsed = urlparse(text)
    except Exception:
        return text
    if not (parsed.username or parsed.password):
        return text
    host = parsed.hostname or ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    return urlunparse(parsed._replace(netloc=host))


def collect_runtime_config(environ: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """Return currently set, non-secret LLM/tick/simulation env vars (sorted, sanitized)."""
    src = environ if environ is not None else os.environ
    out: dict[str, str] = {}
    for name, raw in src.items():
        if not name or is_secret_env_name(name):
            continue
        if name not in _RUNTIME_ENV_EXACT and not name.startswith(_RUNTIME_ENV_PREFIXES):
            continue
        if raw is None:
            continue
        value = str(raw)
        if value == "":
            continue
        out[name] = sanitize_env_value(value)
    return dict(sorted(out.items()))


def _git_output(args: Sequence[str]) -> Optional[str]:
    try:
        completed = subprocess.run(
            ["git", *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=2,
            cwd=str(_repo_root()),
        )
    except Exception:
        return None
    if completed.returncode != 0:
        return None
    text = (completed.stdout or "").strip()
    return text or None


def _repo_root() -> Path:
    here = Path(__file__).resolve()
    for candidate in [here.parent, *here.parents]:
        if (candidate / ".git").exists() or (
            (candidate / "pyproject.toml").exists() and (candidate / "core").is_dir()
        ):
            # Prefer the git checkout root when this is the python/ package dir.
            if (candidate / ".git").exists():
                return candidate
            parent = candidate.parent
            if (parent / ".git").exists():
                return parent
            return candidate
    return Path.cwd()


def resolve_git_commit() -> Optional[str]:
    """Full git SHA: RENDER_GIT_COMMIT, else git rev-parse HEAD, else None."""
    render = (os.environ.get("RENDER_GIT_COMMIT") or "").strip()
    if render:
        return render
    return _git_output(["rev-parse", "HEAD"])


def resolve_git_branch() -> Optional[str]:
    """Git branch: RENDER_GIT_BRANCH, else git rev-parse --abbrev-ref HEAD, else None."""
    render = (os.environ.get("RENDER_GIT_BRANCH") or "").strip()
    if render:
        return render
    return _git_output(["rev-parse", "--abbrev-ref", "HEAD"])


def _levels_dir() -> Path:
    try:
        from core.headless.paths import PYTHON_ROOT

        return PYTHON_ROOT / "levels"
    except Exception:
        return Path(__file__).resolve().parents[2] / "levels"


def compute_level_hashes(levels_dir: Optional[Path] = None) -> dict[str, str]:
    """SHA-256 of every non-archive top-level JSON in python/levels/, keyed by stem."""
    root = Path(levels_dir) if levels_dir is not None else _levels_dir()
    hashes: dict[str, str] = {}
    if not root.is_dir():
        return hashes
    for path in sorted(root.glob("*.json")):
        if not path.is_file():
            continue
        try:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            continue
        hashes[path.stem] = digest
    return hashes


def cached_git_commit() -> Optional[str]:
    _ensure_git_cache()
    return _GIT_COMMIT


def cached_git_branch() -> Optional[str]:
    _ensure_git_cache()
    return _GIT_BRANCH


def cached_level_hashes() -> dict[str, str]:
    """Process-startup cache of level file hashes (zero per-turn overhead)."""
    global _LEVEL_HASHES
    if _LEVEL_HASHES is not None:
        return dict(_LEVEL_HASHES)
    with _CACHE_LOCK:
        if _LEVEL_HASHES is None:
            _LEVEL_HASHES = compute_level_hashes()
        return dict(_LEVEL_HASHES)


def warm_provenance_cache() -> None:
    """Resolve git + level hashes once so later session_meta writes stay cheap."""
    cached_git_commit()
    cached_git_branch()
    cached_level_hashes()


def _ensure_git_cache() -> None:
    global _GIT_COMMIT, _GIT_BRANCH, _GIT_RESOLVED
    if _GIT_RESOLVED:
        return
    with _CACHE_LOCK:
        if _GIT_RESOLVED:
            return
        _GIT_COMMIT = resolve_git_commit()
        _GIT_BRANCH = resolve_git_branch()
        _GIT_RESOLVED = True


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _append_jsonl(session_id: str, record: Mapping[str, Any]) -> None:
    path = trajectory_path(session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line)


def _session_meta_already_written(session_id: str) -> bool:
    if session_id in _SESSION_META_WRITTEN:
        return True
    path = trajectory_path(session_id)
    if not path.exists():
        return False
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(rec, dict) and rec.get("type") == "session_meta":
                    _SESSION_META_WRITTEN.add(session_id)
                    return True
    except OSError:
        return False
    return False


def log_session_meta(
    session_id: str,
    *,
    entry: Optional[Mapping[str, Any]] = None,
) -> None:
    """Stamp a session_meta header row once per session if PLAYTEST_TELEMETRY is enabled."""
    if not is_telemetry_enabled():
        return
    sid = session_id or "unknown"
    try:
        if _session_meta_already_written(sid):
            return
        tags = extract_playtest_tags(entry)
        record: dict[str, Any] = {
            "type": "session_meta",
            "ts": _utc_now_iso(),
            "session_id": session_id,
            "participant": tags["participant"],
            "cohort": tags["cohort"],
            "source": tags["source"],
            "consent": tags["consent"],
            "brief": tags["brief"],
            "git_commit": cached_git_commit(),
            "git_branch": cached_git_branch(),
            "level_hashes": cached_level_hashes(),
            "runtime_config": collect_runtime_config(),
        }
        _append_jsonl(session_id, record)
        _SESSION_META_WRITTEN.add(sid)
    except Exception:
        return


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
    queued_input: Optional[str] = None,
) -> None:
    """Append one per-tick trajectory record if PLAYTEST_TELEMETRY is enabled."""
    if not is_telemetry_enabled():
        return
    try:
        log_session_meta(session_id, entry=entry)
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
            "queued_input": queued_input if queued_input else None,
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
        log_session_meta(session_id, entry=entry)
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
