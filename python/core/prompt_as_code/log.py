"""Compile-time logs for the prompt-as-code checker and LLM analyses.

Turn prompts and replies stay in the existing session logs
(PERSISTENT_DATA_DIR/llm_logs/<session_id>/, which is /data/llm_logs/<session_id>/
when the Render disk is mounted at /data). This module only records compile-time
events, under PROMPT_AS_CODE_ANALYSIS_CACHE_DIR:

  <cache>/logs/compile.jsonl
      compile_start, compile_end, checker, analysis calls, batches, cache hits, skips
  <cache>/logs/usage_<level>.json
      running token and cost totals for that level's compile passes
  <cache>/findings/<level>.json
      latest deterministic checker findings for that level
  <cache>/findings/<level>_analysis.json
      latest LLM analysis findings for that level
  <cache>/<sha256>.json
      one verdict file per analysis cache key (written by llm_check)

On the dev service the cache dir is /data/prompt_as_code_cache.
With the variable unset, the cache is python/.cache/prompt_as_code_analysis.
A JSONL that grows past the cap is renamed to a single .1 backup.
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


def compile_log_path() -> Path:
    return logs_dir() / "compile.jsonl"


def findings_path(level: str, analysis: bool = False) -> Path:
    name = _safe(level or "unknown")
    if analysis:
        name += "_analysis"
    return logs_dir().parent / "findings" / f"{name}.json"


def write_findings(level: str, findings: Any, *, analysis: bool = False) -> None:
    """Replace the latest findings file for a level. Never raises.

    The previous file is not read and not merged. A rewrite drops every row
    the caller did not pass, including rows from an analysis that no longer runs.
    """
    try:
        path = findings_path(level, analysis=analysis)
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"level": level, "ts": _now(), "findings": findings}
        text = json.dumps(payload, ensure_ascii=False, default=str, indent=2) + "\n"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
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


def add_level_usage(level: str, **totals: float) -> None:
    """Add this compile pass's numbers to <cache>/logs/usage_<level>.json."""
    path = logs_dir() / f"usage_{_safe(level)}.json"
    current: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                current = loaded
        except json.JSONDecodeError:
            current = {}
    for key, value in totals.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        current[key] = current.get(key, 0) + value
    current["level"] = level
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")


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

