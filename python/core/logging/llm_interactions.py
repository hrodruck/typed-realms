"""
Per-session logging of all raw interactions with the game simulator LLM (mercury-3).

These logs are *never* shown to players. They live only on the Python core side
in llm_logs/<session_id>/ so that developers and the Grok Build Tester can
debug exactly what prompt was sent and what the simulator replied on any turn.

The thin Godot client (and any future thin clients) have zero access to this.

Persistence note: these files are written to disk and *persist*
indefinitely (even after in-memory sessions expire via TTL cleanup). This is
intentional — historical simulator I/O is valuable for repros and debugging.
Session expiration only removes the live in-memory GameSession/Orchestrator.

The directory is under PERSISTENT_DIR (llm_logs/) when PERSISTENT_DATA_DIR env
is set (e.g. the Render disk mount path). Otherwise under the project root.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


# One-time guards (module level)
_root_printed = False


def _sanitize_for_fs(name: str, max_len: int = 80) -> str:
    """Make a string safe for use in directory/file names."""
    if not name:
        return "unnamed"
    # Replace anything not alphanum, dash, underscore with '-'
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-")
    if not cleaned:
        cleaned = "unnamed"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("-")
    return cleaned


def get_llm_logs_dir() -> Path:
    """Return (and ensure) the root directory for all per-session LLM logs."""
    # Use absolute import. This is safe once the core is running (the server
    # has already successfully imported core.* modules). It also eliminates
    # any risk of runtime "relative import with no known parent package"
    # failures depending on how uvicorn / uv / python -m launch the app.
    from core.headless.paths import LLM_LOGS_DIR as _LLM_LOGS_DIR

    root = _LLM_LOGS_DIR
    root.mkdir(parents=True, exist_ok=True)

    # One-time visibility (printed to the backend console only).
    # This is the key diagnostic: if the user sees logs in an unexpected
    # location, the find_python_root() heuristic picked a different tree
    # (common with git worktrees, different CWDs, or uv launch contexts).
    global _root_printed
    if not _root_printed:
        print(f"[LLMLogger] LLM interaction logs will be written under: {root.resolve()}")
        _root_printed = True

    return root


def get_session_log_dir(session_id: str) -> Path:
    """Return the directory for one specific session's LLM interaction logs."""
    safe = _sanitize_for_fs(session_id or "unknown-session", max_len=64)
    d = get_llm_logs_dir() / safe
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_text_safely(path: Path, content: str) -> None:
    """Write (or append) UTF-8 text, never crash the caller."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8", errors="replace") as f:
            f.write(content)
    except Exception as e:
        # Always surface the concrete error when writes fail. This is the
        # most common silent reason for "I have the key and real LLM calls
        # are happening, but llm_logs/ stays empty".
        print(f"[LLMLogger] WARNING: failed to write log file {path}: {e}")


def _fmt_ms(value: Any) -> str:
    return f"{float(value):.2f}"


def _usage_meta_lines(usage: Any) -> list[str]:
    """Token fields from an LLMUsage (or similar), if the provider already reported them."""
    if usage is None:
        return []
    def _get(name: str, default: Any = None) -> Any:
        if isinstance(usage, dict):
            return usage.get(name, default)
        return getattr(usage, name, default)

    lines: list[str] = []
    for key in ("input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens"):
        val = _get(key)
        if val is None:
            continue
        lines.append(f"{key}: {val}")
    estimated = _get("estimated")
    if estimated is not None:
        lines.append(f"usage_estimated: {str(bool(estimated)).lower()}")
    return lines


def log_llm_interaction(
    session_id: str,
    *,
    turn: int,
    prompt: str,
    response: Optional[str],
    command: Optional[str] = None,
    error: Optional[str] = None,
    model: Optional[str] = None,
    kind: Optional[str] = None,
    started_at: Optional[str] = None,
    latency_ms: Optional[float] = None,
    role: Optional[str] = None,
    escalated: Optional[bool] = None,
    router_ms: Optional[float] = None,
    solver_ms: Optional[float] = None,
    tick_latency_ms: Optional[float] = None,
    usage: Any = None,
) -> None:
    """
    Record one complete (or failed) round-trip with the game LLM.

    Creates:
      llm_logs/<session_id>/
        interactions.log          (append-only human/grep-friendly transcript)
        turns/
          001_foo-bar_prompt.txt
          001_foo-bar_response.txt
          001_foo-bar_meta.txt

    All file operations are best-effort and will never raise to the game loop.
    """
    if not session_id:
        session_id = "unknown"

    log_dir = get_session_log_dir(session_id)
    turns_dir = log_dir / "turns"
    turns_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    cmd = (command or "").strip()
    cmd_label = _sanitize_for_fs(cmd, max_len=48) if cmd else "start"
    turn_label = f"{turn:03d}_{cmd_label}"

    extra: list[str] = []
    if kind:
        extra.append(f"kind: {kind}")
    if started_at:
        extra.append(f"started_at: {started_at}")
    if latency_ms is not None:
        extra.append(f"latency_ms: {_fmt_ms(latency_ms)}")
    if role:
        extra.append(f"role: {role}")
    if escalated is not None:
        extra.append(f"escalated: {str(bool(escalated)).lower()}")
    if router_ms is not None:
        extra.append(f"router_ms: {_fmt_ms(router_ms)}")
    if solver_ms is not None:
        extra.append(f"solver_ms: {_fmt_ms(solver_ms)}")
    if tick_latency_ms is not None:
        extra.append(f"tick_latency_ms: {_fmt_ms(tick_latency_ms)}")
    extra.extend(_usage_meta_lines(usage))

    # --- interactions.log (master chronological file) ---
    header = f"\n{'='*70}\n"
    header += f"[{ts}] SESSION={session_id} TURN={turn}"
    if cmd:
        header += f" CMD={cmd!r}"
    if model:
        header += f" MODEL={model}"
    if error:
        header += " [ERROR]"
    header += "\n"
    if extra:
        header += "\n".join(extra) + "\n"

    block = header
    block += f"--- PROMPT (len={len(prompt)}) ---\n"
    block += prompt.rstrip() + "\n"

    if error:
        block += f"\n--- ERROR ---\n{error}\n"
    else:
        resp_text = response or "(no response captured)"
        block += f"\n--- RESPONSE (len={len(resp_text)}) ---\n"
        block += resp_text.rstrip() + "\n"

    block += "--- END INTERACTION ---\n"

    _write_text_safely(log_dir / "interactions.log", block)

    # --- Per-turn raw files (easy to open in editor for a specific turn) ---
    prefix = turns_dir / turn_label

    _write_text_safely(prefix.with_name(prefix.name + "_prompt.txt"), prompt + "\n")

    if error:
        _write_text_safely(prefix.with_name(prefix.name + "_error.txt"), error + "\n")
    elif response is not None:
        _write_text_safely(prefix.with_name(prefix.name + "_response.txt"), response + "\n")

    # Tiny sidecar for quick lookup (no JSON dep needed)
    meta_lines = [
        f"timestamp: {ts}",
        f"session_id: {session_id}",
        f"turn: {turn}",
        f"command: {cmd or '(start)'}",
        f"model: {model or 'unknown'}",
        f"prompt_len: {len(prompt)}",
        f"response_len: {len(response) if response else 0}",
        f"error: {error or ''}",
        *extra,
    ]
    _write_text_safely(prefix.with_name(prefix.name + "_meta.txt"), "\n".join(meta_lines) + "\n")
