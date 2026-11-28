"""Debug log of level-editing calls (level assistant and sprite previews), one JSON line each.

Never shown to players or designers. Written to /data/level_assistant_calls.jsonl on the
Render disk (LEVEL_CALL_LOG_FILE overrides; local runs use python/obs/). Each record has the
UTC timestamp, endpoint, level name, the designer's message, the model's raw reply text(s),
the proposed patch or the parse/validation error, the HTTP status, latency and a cost
estimate. No IP address, session id, token or other identifying data is written.

Size rotation keeps the disk safe: when the file passes LEVEL_CALL_LOG_MAX_BYTES (default
20 MB) it becomes .1 (the old .1 becomes .2, and so on, LEVEL_CALL_LOG_BACKUPS = 2 kept), so
the log never uses more than about 60 MB. Long text fields are clipped. Logging never raises.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

FILE_NAME = "level_assistant_calls.jsonl"
DEFAULT_MAX_BYTES = 20 * 1024 * 1024
DEFAULT_BACKUPS = 2
MAX_FIELD_CHARS = 20_000

_lock = threading.Lock()


def log_path() -> Path:
    override = os.getenv("LEVEL_CALL_LOG_FILE", "").strip()
    if override:
        return Path(override)
    from core.headless.paths import writable_dir

    if Path("/data").is_dir() and writable_dir(Path("/data"), create=False):
        return Path("/data") / FILE_NAME
    return Path(__file__).resolve().parents[2] / "obs" / FILE_NAME


def _int_env(name: str, default: int) -> int:
    try:
        return max(0, int(os.getenv(name, "").strip() or default))
    except ValueError:
        return default


def _clip(value: Any) -> Any:
    if isinstance(value, str):
        return value if len(value) <= MAX_FIELD_CHARS else value[:MAX_FIELD_CHARS] + f"...[+{len(value) - MAX_FIELD_CHARS} chars]"
    if isinstance(value, Mapping):
        return {str(k): _clip(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clip(v) for v in value]
    return value


def _rotate(path: Path, backups: int) -> None:
    if backups <= 0:
        path.unlink(missing_ok=True)
        return
    for i in range(backups, 0, -1):
        src = path.with_name(f"{path.name}.{i - 1}") if i > 1 else path
        dst = path.with_name(f"{path.name}.{i}")
        if src.exists():
            os.replace(src, dst)


def log_call(endpoint: str, **fields: Any) -> None:
    """Append one record. Fields with value None are dropped. Never raises."""
    try:
        record = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "endpoint": endpoint}
        record.update({k: _clip(v) for k, v in fields.items() if v is not None})
        line = json.dumps(record, ensure_ascii=False, default=str) + "\n"
        path = log_path()
        max_bytes = _int_env("LEVEL_CALL_LOG_MAX_BYTES", DEFAULT_MAX_BYTES)
        backups = _int_env("LEVEL_CALL_LOG_BACKUPS", DEFAULT_BACKUPS)
        with _lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            if max_bytes and path.exists() and path.stat().st_size + len(line.encode("utf-8")) > max_bytes:
                _rotate(path, backups)
            with path.open("a", encoding="utf-8") as f:
                f.write(line)
    except Exception as e:  # pragma: no cover - logging must never break a request
        print(f"level call log failed: {type(e).__name__}: {e}", file=sys.stderr)
