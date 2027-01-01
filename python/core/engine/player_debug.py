"""Per-player debug data: the model calls of this player's own turns, sent back in the turn's
own response and kept by the client in the browser. No route reads server logs or other sessions.

Set PLAYER_DEBUG=off on the server to stop sending it (default on). The calls carry the prompt,
so a player can read hidden realm details; turn it off for a build that should not show them.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional


def player_debug_enabled() -> bool:
    return os.getenv("PLAYER_DEBUG", "").strip().lower() not in ("off", "false", "0", "no")


def _usage_fields(usage: Any) -> Dict[str, Any]:
    if usage is None:
        return {}
    out: Dict[str, Any] = {}
    for key in ("input_tokens", "output_tokens", "reasoning_tokens", "cached_tokens"):
        value = usage.get(key) if isinstance(usage, dict) else getattr(usage, key, None)
        if isinstance(value, int) and not isinstance(value, bool):
            out[key] = value
    return out


def debug_call(
    *,
    kind: Optional[str],
    command: Optional[str],
    role: Optional[str],
    model: Optional[str],
    prompt: str,
    response: Optional[str],
    error: Optional[str],
    latency_ms: Optional[float],
    escalated: Optional[bool],
    usage: Any,
    reasoning: Optional[str] = None,
) -> Dict[str, Any]:
    """One model call as the debug panel shows it."""
    record = {
        "kind": kind or "",
        "command": command or "",
        "role": role or "",
        "model": model or "",
        "prompt": prompt or "",
        "response": response or "",
        "error": error or "",
        "latency_ms": latency_ms,
        "escalated": escalated,
        "usage": _usage_fields(usage),
    }
    if reasoning:
        record["reasoning"] = reasoning
    return record


def drain(calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Take the calls recorded since the last response."""
    taken = list(calls)
    calls.clear()
    return taken
