"""JSONL logs for turns and for compile-time checks.

Files live under PROMPT_AS_CODE_ANALYSIS_CACHE_DIR/logs (on the dev service,
/data/prompt_as_code_cache/logs). One JSONL per session, one for compile-time
events, and prompt bodies stored once per SHA-256. A file that grows past the
cap is renamed to a single backup and started again.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_MAX_BYTES = 4_000_000
_MAX_PROMPT_FILES = 200
_SAFE_ID = re.compile(r"[^A-Za-z0-9._-]+")


def logs_dir() -> Path:
    raw = os.getenv("PROMPT_AS_CODE_ANALYSIS_CACHE_DIR", "").strip()
    if raw:
        base = Path(raw)
    else:
        base = Path(__file__).resolve().parents[2] / ".cache" / "prompt_as_code_analysis"
    return base / "logs"


def session_log_path(session_id: str) -> Path:
    return logs_dir() / "sessions" / f"{_safe(session_id)}.jsonl"


def compile_log_path() -> Path:
    return logs_dir() / "compile.jsonl"


def log_turn(
    *,
    session_id: str,
    level: str,
    command: str,
    prompt: str,
    response: str,
    parsed: dict[str, Any] | None = None,
    state_diff: dict[str, Any] | None = None,
    errors: list[str] | None = None,
    latency_ms: float | None = None,
    usage: Any = None,
    model: str | None = None,
    provider: str | None = None,
    params: dict[str, Any] | None = None,
    kind: str = "turn",
) -> None:
    """Append one turn or tick. Never raises."""
    try:
        digest = _store_prompt(prompt or "")
        _append(session_log_path(session_id), {
            "ts": _now(),
            "kind": kind,
            "session_id": session_id,
            "level": level,
            "command": command,
            "prompt_sha256": digest,
            "model": model or "",
            "provider": provider or "",
            "params": params or {},
            "response": response or "",
            "parsed": parsed or {},
            "state_diff": state_diff or {},
            "errors": errors or [],
            "latency_ms": latency_ms,
            "usage": _usage(usage),
        })
    except Exception:
        return


def log_compile(event: str, **fields: Any) -> None:
    """Append one compile-time event (checker, analysis call, cache hit, skip)."""
    try:
        prompt = fields.pop("prompt", None)
        if isinstance(prompt, str) and prompt:
            fields["prompt_sha256"] = _store_prompt(prompt)
        response = fields.get("response")
        if isinstance(response, str) and len(response) > 8000:
            fields["response"] = response[:8000] + "…truncated"
        record = {"ts": _now(), "kind": "compile", "event": event}
        record.update(fields)
        _append(compile_log_path(), record)
    except Exception:
        return


def read_jsonl(path: Path, limit: int = 200) -> list[dict[str, Any]]:
    """The last `limit` records. A missing file is an empty list."""
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    out: list[dict[str, Any]] = []
    for line in lines[-max(1, limit):]:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def read_prompt(digest: str) -> str:
    path = logs_dir() / "prompts" / f"{_safe(digest)}.txt"
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def _store_prompt(text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    folder = logs_dir() / "prompts"
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / f"{digest}.txt"
    if not dest.exists():
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, dest)
        _cap_prompts(folder)
    return digest


def _cap_prompts(folder: Path) -> None:
    files = [path for path in folder.glob("*.txt") if path.is_file()]
    extra = len(files) - _MAX_PROMPT_FILES
    if extra <= 0:
        return
    files.sort(key=lambda path: path.stat().st_mtime)
    for path in files[:extra]:
        path.unlink(missing_ok=True)


def _append(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size >= _MAX_BYTES:
        backup = path.with_name(path.name + ".1")
        if backup.exists():
            backup.unlink()
        path.replace(backup)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _safe(value: str) -> str:
    cleaned = _SAFE_ID.sub("_", value or "unknown").strip("._")
    return cleaned or "unknown"


def _usage(usage: Any) -> dict[str, int]:
    if usage is None:
        return {"input_tokens": 0, "output_tokens": 0}
    if isinstance(usage, dict):
        return {
            "input_tokens": int(usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
        }
    return {
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
    }
