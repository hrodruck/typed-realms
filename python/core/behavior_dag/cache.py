"""In-memory and on-disk cache of compiled Behavior DAG artifacts, keyed by sha256."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

_lock = threading.Lock()
_memory: dict[str, dict[str, Any]] = {}


def cache_dir() -> Path:
    raw = os.getenv("BEHAVIOR_DAG_CACHE_DIR", "").strip()
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parents[2] / ".cache" / "behavior_dag"


def clear_compile_cache() -> None:
    with _lock:
        _memory.clear()


def lookup(digest: str, directory: Path | None = None) -> dict[str, Any] | None:
    with _lock:
        hit = _memory.get(digest)
        if hit is not None:
            return dict(hit)
    path = (directory or cache_dir()) / f"{digest}.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("rules"), dict):
        return None
    with _lock:
        _memory[digest] = data
    return dict(data)


def store(digest: str, artifact: dict[str, Any], directory: Path | None = None) -> None:
    payload = dict(artifact)
    with _lock:
        _memory[digest] = payload
    folder = directory or cache_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{digest}.json"
        fd, tmp_name = tempfile.mkstemp(prefix=f"{digest}.", suffix=".tmp", dir=str(folder))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
    except Exception:
        # Memory still holds the artifact for this process.
        return
