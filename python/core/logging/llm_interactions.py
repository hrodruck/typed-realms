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

llm_logs/costs.jsonl is the global ledger for paid calls (game turns, analyses,
moderation, the level assistant, and image generation). FAL flux-2 is priced
per image from IMAGE_PRICES_PER_IMAGE. Grok Imagine has no row and stays
unpriced. A model with no row in the token table is unpriced too.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

from core.llm.usage import account_cost, cost_usd, format_cost_usd, is_reported_usage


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


def _usage_get(usage: Any, name: str, default: Any = None) -> Any:
    if isinstance(usage, dict):
        return usage.get(name, default)
    return getattr(usage, name, default)


def _usage_meta_lines(usage: Any, *, provider: Optional[str] = None) -> list[str]:
    """Token counts, provider, and estimated USD. Null when the provider reported no usage
    (never a character-length guess)."""
    lines: list[str] = []
    provider = provider or (None if usage is None else _usage_get(usage, "provider"))
    if provider:
        lines.append(f"provider: {provider}")
    reported = is_reported_usage(usage)
    if reported:
        for key in ("input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens"):
            val = _usage_get(usage, key)
            lines.append(f"{key}: {0 if val is None else val}")
        lines.append(f"cost_usd: {format_cost_usd(cost_usd(usage))}")
        lines.append("usage_estimated: false")
    else:
        for key in ("input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens"):
            lines.append(f"{key}: null")
        lines.append("cost_usd: null")
        if usage is not None:
            lines.append("usage_estimated: true")
    return lines


_TOTALS_KEYS = (
    "calls",
    "calls_with_usage",
    "calls_missing_usage",
    "unknown_cost_calls",
    "input_tokens",
    "output_tokens",
    "reasoning_tokens",
    "cached_tokens",
    "images",
)


def _read_usage_totals(path: Path) -> dict[str, Any]:
    totals: dict[str, Any] = {key: 0 for key in _TOTALS_KEYS}
    totals["cost_usd"] = 0.0
    if not path.is_file():
        return totals
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if ": " not in line:
                continue
            key, val = line.split(": ", 1)
            if key == "cost_usd":
                try:
                    totals[key] = float(val)
                except ValueError:
                    pass
            elif key in totals:
                try:
                    totals[key] = int(val)
                except ValueError:
                    pass
    except OSError:
        pass
    return totals


def _write_usage_totals(path: Path, totals: dict[str, Any]) -> None:
    lines = [f"{key}: {totals[key]}" for key in _TOTALS_KEYS]
    lines.append(f"cost_usd: {format_cost_usd(totals['cost_usd'])}")
    _write_text_overwrite(path, "\n".join(lines) + "\n")


def _write_text_overwrite(path: Path, content: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    except Exception as e:
        print(f"[LLMLogger] WARNING: failed to write log file {path}: {e}")


def _update_session_totals(log_dir: Path, usage: Any) -> dict[str, Any]:
    path = log_dir / "usage_totals.txt"
    totals = _read_usage_totals(path)
    totals["calls"] += 1
    if is_reported_usage(usage):
        totals["calls_with_usage"] += 1
        for key in ("input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens"):
            val = _usage_get(usage, key)
            totals[key] += int(val or 0)
        call_cost = cost_usd(usage)
        if call_cost is None:
            totals["unknown_cost_calls"] += 1
        else:
            totals["cost_usd"] += call_cost
    else:
        totals["calls_missing_usage"] += 1
    _write_usage_totals(path, totals)
    return totals


def _session_totals_line(totals: dict[str, Any]) -> str:
    return (
        "session_totals: "
        f"calls={totals['calls']} "
        f"with_usage={totals['calls_with_usage']} "
        f"missing_usage={totals['calls_missing_usage']} "
        f"in={totals['input_tokens']} "
        f"out={totals['output_tokens']} "
        f"reasoning={totals['reasoning_tokens']} "
        f"cached={totals['cached_tokens']} "
        f"images={totals['images']} "
        f"cost_usd={format_cost_usd(totals['cost_usd'])}"
    )


# Cost tags for game calls (context-local, so concurrent sessions never mix). The engine sets them
# around a tick; the ledger adds them to each game call written inside.
import contextvars

GAME_SOURCES = {"game_llm", "start", "tick", "arrival", "multiplayer", "background", "speculation", "recompute"}

_ledger_tags: "contextvars.ContextVar[dict | None]" = contextvars.ContextVar("ledger_tags", default=None)
_ledger_buffer: "contextvars.ContextVar[list | None]" = contextvars.ContextVar("ledger_buffer", default=None)


def set_ledger_tags(tags):
    return _ledger_tags.set(dict(tags) if tags else None)


def reset_ledger_tags(token) -> None:
    _ledger_tags.reset(token)


def start_ledger_buffer() -> list:
    buf: list = []
    _ledger_buffer.set(buf)
    return buf


def flush_ledger_buffer(buf: list, arrival_room: str | None = None, **extra) -> list:
    """Write the buffered game calls. A start or arrival call is in the room the player ended up in
    (arrival_room), which is only known once the call is done. Returns their timestamps."""
    _ledger_buffer.set(None)
    out = []
    for rec in buf:
        rec.update(extra)
        if arrival_room and rec.get("source") in ("arrival", "start"):
            rec["room"] = arrival_room
        try:
            _append_ledger(rec)
        except Exception:
            pass
        out.append(rec.get("ts"))
    buf.clear()
    return out


def write_ledger_event(source: str, session_id: str | None, **fields) -> None:
    """A follow-up line (e.g. the outcome of speculative calls); not a paid call itself."""
    rec = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "source": source,
           "session_id": session_id, "cost_usd": None, "cost_status": "event"}
    rec.update(fields)
    try:
        _append_ledger(rec)
    except Exception:
        pass


def record_paid_call(
    *,
    source: str,
    model: str | None = None,
    usage: Any = None,
    session_id: str | None = None,
    level: str | None = None,
    error: str | None = None,
    provider: str | None = None,
    note: str | None = None,
    cost_usd: float | None = None,
    cost_status: str | None = None,
    images: int | None = None,
) -> None:
    """Append one paid API call to llm_logs/costs.jsonl.

    Pass cost_usd and cost_status for an image charge. Otherwise the token
    table decides. Unknown models stay unpriced. Estimated token counts are
    marked estimated and are not treated as a provider invoice.
    """
    import json

    from core.headless.paths import LLM_LOGS_DIR

    if cost_status is None:
        amount, status = account_cost(usage)
        if error and usage is None:
            status = "unpriced"
            amount = None
    else:
        amount, status = cost_usd, cost_status
    numbers = {
        "input_tokens": int(_usage_get(usage, "input_tokens", 0) or 0) if usage is not None else None,
        "output_tokens": int(_usage_get(usage, "output_tokens", 0) or 0) if usage is not None else None,
        "reasoning_tokens": int(_usage_get(usage, "reasoning_tokens", 0) or 0) if usage is not None else None,
        "cached_tokens": int(_usage_get(usage, "cached_tokens", 0) or 0) if usage is not None else None,
    }
    record = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
        "source": source,
        "model": model,
        "provider": provider,
        "session_id": session_id,
        "level": level,
        "cost_usd": amount,
        "cost_status": status,
        "images": images,
        "error": error,
        "note": note,
        **numbers,
    }
    tags = _ledger_tags.get() if source in GAME_SOURCES else None
    if tags:
        record.update({k: v for k, v in tags.items() if k not in record or record.get(k) is None})
        if source in ("arrival", "start", "speculation"):
            record["trigger"] = source
    buffer = _ledger_buffer.get()
    if buffer is not None and tags:
        buffer.append(record)  # written when the tick ends (an arrival's room is known by then)
        return record.get("ts")
    _append_ledger(record)
    if session_id and status == "priced" and images:
        _add_session_image_cost(session_id, images=int(images), cost=float(amount or 0.0))
    return record.get("ts")


def _append_ledger(record: Dict[str, Any]) -> None:
    import json

    from core.headless.paths import LLM_LOGS_DIR

    path = LLM_LOGS_DIR / "costs.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size >= 4_000_000:
        # Rotate to a dated file (nothing is deleted; older rotations used costs.jsonl.1).
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = path.with_name(f"costs.{stamp}.jsonl")
        n = 1
        while backup.exists():
            backup = path.with_name(f"costs.{stamp}.{n}.jsonl")
            n += 1
        path.replace(backup)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def _add_session_image_cost(session_id: str, *, images: int, cost: float) -> None:
    """Add a priced image call to llm_logs/<session>/usage_totals.txt."""
    log_dir = get_session_log_dir(session_id)
    path = log_dir / "usage_totals.txt"
    totals = _read_usage_totals(path)
    totals["calls"] += 1
    totals["calls_with_usage"] += 1
    totals["images"] += images
    totals["cost_usd"] += cost
    _write_usage_totals(path, totals)


def store_state_snapshot(session_id: str, grid: Any, objects: Any) -> str:
    """Write grid and objects once per distinct content hash. Returns the hash."""
    import hashlib
    import json

    payload = json.dumps(
        {"grid": grid, "objects": objects},
        sort_keys=True,
        default=str,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    directory = get_session_log_dir(session_id or "unknown") / "states"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{digest}.json"
    if not path.exists():
        path.write_text(payload + "\n", encoding="utf-8")
    return digest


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
    provider: Optional[str] = None,
    program_sha256: Optional[str] = None,
    escalation_reason: Optional[str] = None,
    router_decision: Optional[str] = None,
    reasoning: Optional[str] = None,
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
    if program_sha256:
        extra.append(f"program_sha256: {program_sha256}")
    if router_decision:
        extra.append(f"router_decision: {router_decision}")
    if escalation_reason:
        extra.append(f"escalation_reason: {escalation_reason}")
    extra.extend(_usage_meta_lines(usage, provider=provider))
    try:
        record_paid_call(
            source=kind or "game_llm",
            model=model,
            usage=usage,
            session_id=session_id,
            error=error,
            provider=provider,
        )
    except Exception:
        pass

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

    if reasoning:
        block += f"\n--- REASONING (len={len(reasoning)}) ---\n" + reasoning.rstrip() + "\n"
    if error and response and reasoning is not None:
        block += f"\n--- RESPONSE (len={len(response)}) ---\n" + response.rstrip() + "\n"

    block += "--- END INTERACTION ---\n"

    totals = _update_session_totals(log_dir, usage)
    block += _session_totals_line(totals) + "\n"

    _write_text_safely(log_dir / "interactions.log", block)

    # --- Per-turn raw files (easy to open in editor for a specific turn) ---
    prefix = turns_dir / turn_label

    _write_text_safely(prefix.with_name(prefix.name + "_prompt.txt"), prompt + "\n")

    if error:
        _write_text_safely(prefix.with_name(prefix.name + "_error.txt"), error + "\n")
    elif response is not None:
        _write_text_safely(prefix.with_name(prefix.name + "_response.txt"), response + "\n")

    if reasoning:
        _write_text_safely(prefix.with_name(prefix.name + "_reasoning.txt"), reasoning + "\n")
    if error and response and reasoning is not None:
        # Keep unparseable replies that were requested alongside their errors.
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


def log_turn_outcome(
    session_id: str,
    *,
    turn: int,
    command: str = "",
    level: str = "",
    parsed: Optional[dict] = None,
    state_diff: Optional[dict] = None,
    errors: Optional[list] = None,
    latency_ms: Optional[float] = None,
    program_sha256: str = "",
    router_decision: str = "",
    escalation_reason: str = "",
    state_sha256: str = "",
) -> None:
    """Append the parsed result of a turn to the same session log as the prompt.

    Writes into llm_logs/<session_id>/interactions.log and
    llm_logs/<session_id>/turns/NNN_<command>_applied.txt.
    """
    import json

    if not session_id:
        session_id = "unknown"
    log_dir = get_session_log_dir(session_id)
    turns_dir = log_dir / "turns"
    turns_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    cmd = (command or "").strip()
    cmd_label = _sanitize_for_fs(cmd, max_len=48) if cmd else "start"
    payload = {
        "timestamp": ts,
        "session_id": session_id,
        "turn": turn,
        "level": level,
        "command": cmd or "(start)",
        "latency_ms": None if latency_ms is None else round(float(latency_ms), 2),
        "errors": errors or [],
        "parsed": parsed or {},
        "state_diff": state_diff or {},
        "program_sha256": program_sha256,
        "router_decision": router_decision,
        "escalation_reason": escalation_reason,
        "state_sha256": state_sha256,
    }
    body = json.dumps(payload, ensure_ascii=False, default=str, indent=2) + "\n"
    prefix = turns_dir / f"{turn:03d}_{cmd_label}"
    _write_text_safely(prefix.with_name(prefix.name + "_applied.txt"), body)
    block = (
        f"\n{'='*70}\n"
        f"[{ts}] SESSION={session_id} TURN={turn} APPLIED"
        + (f" CMD={cmd!r}" if cmd else "")
        + (f" LEVEL={level}" if level else "")
        + "\n"
        + body
        + "--- END APPLIED ---\n"
    )
    _write_text_safely(log_dir / "interactions.log", block)
