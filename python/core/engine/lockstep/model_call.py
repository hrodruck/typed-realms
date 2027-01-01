"""Model call and strict JSON plan parser for lockstep mode.

Uses Cerebras inkling-2-small, reasoning low, max_completion_tokens ~3000,
streaming via generate_stream, with a single short retry policy bounded by the
next scheduled send (so a 429 never freezes past s + P).
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from typing import Any, Optional

from core.llm.cerebras_client import CerebrasClient
from core.llm.json_extract import extract_json_object
from core.logging.llm_interactions import log_llm_interaction

from .clock import LockstepConfig
from .sim import RoomPlan, ScheduledEvent, ScheduledMovement


@dataclass
class CallTelemetry:
    model: str
    latency_s: float
    prompt_tokens: int = 0
    completion_tokens: int = 0
    empty_retries: int = 0
    error: Optional[str] = None
    raw_reply: str = ""


def parse_room_plan(raw_text: str, takeover_at: float) -> RoomPlan:
    """Parse strict JSON model output into a RoomPlan. Zero string-matching on narration."""
    data = extract_json_object(raw_text) if raw_text else None
    if not isinstance(data, dict):
        try:
            data = json.loads(raw_text)
        except Exception:
            data = {}
    if not isinstance(data, dict):
        return RoomPlan(takeover_at=takeover_at, open=True)

    movements: list[ScheduledMovement] = []
    for item in data.get("movements") or []:
        if not isinstance(item, dict):
            continue
        actor = str(item.get("actor") or "").strip()
        entry = str(item.get("entry") or "").strip()
        if not actor or not entry:
            continue
        try:
            at = float(item.get("at", takeover_at))
        except (TypeError, ValueError):
            at = takeover_at
        target_raw = item.get("target")
        target = str(target_raw).strip() if target_raw is not None and str(target_raw).strip() else None
        cmd_id = str(item.get("command_id") or "").strip() or None
        movements.append(ScheduledMovement(at=max(takeover_at, at), actor=actor, entry=entry, target=target, command_id=cmd_id))

    events: list[ScheduledEvent] = []
    valid_kinds = {"set_state", "place", "remove", "mark", "clear_mark", "narrate", "change_room"}
    for item in data.get("events") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in valid_kinds:
            continue
        try:
            at = float(item.get("at", takeover_at))
        except (TypeError, ValueError):
            at = takeover_at
        payload = {k: v for k, v in item.items() if k not in ("at", "kind")}
        events.append(ScheduledEvent(at=max(takeover_at, at), kind=kind, payload=payload))

    done_commands = [str(x).strip() for x in (data.get("done_commands") or []) if str(x).strip()]

    next_cutoff: Optional[float] = None
    if data.get("next_cutoff") is not None:
        try:
            next_cutoff = float(data["next_cutoff"])
        except (TypeError, ValueError):
            next_cutoff = None

    raw_open = data.get("open", True)
    is_open = bool(raw_open) if isinstance(raw_open, bool) else True

    return RoomPlan(
        takeover_at=takeover_at,
        events=events,
        movements=movements,
        done_commands=done_commands,
        next_cutoff=next_cutoff,
        open=is_open,
    )


async def run_lockstep_model_call(
    *,
    session_id: str,
    room_id: str,
    call_index: int,
    prompt: str,
    takeover_at: float,
    config: LockstepConfig,
    timeout_s: Optional[float] = None,
    use_mock: bool = False,
) -> tuple[RoomPlan, CallTelemetry]:
    """Run one streamed lockstep call on Cerebras inkling-2-small.

    Single short retry policy:
    - CerebrasClient uses max_retries=1 and rate_limit_max_delay=0.6s (no stacked double retries).
    - Retry once ONLY on an empty non-error reply, while staying within timeout_s (<= P).
    - Never retry past the next scheduled send; on timeout/429 return error so caller skips to next send.
    """
    t0 = time.monotonic()
    if use_mock:
        plan = RoomPlan(takeover_at=takeover_at, open=False)
        return plan, CallTelemetry(model="mock", latency_s=0.0)

    budget_s = float(timeout_s) if timeout_s is not None and timeout_s > 0 else float(config.period_s)
    deadline = t0 + budget_s

    client = CerebrasClient(
        default_model=config.model,
        reasoning_effort=config.reasoning_effort,
        max_completion_tokens=config.max_completion_tokens,
        timeout=max(1.0, budget_s),
        prompt_cache_key=f"lockstep:{room_id}",
    )
    # Single short retry policy: never double-retry on top of CerebrasClient.
    client.max_retries = 1
    client.retry_base = 0.35
    client.rate_limit_max_delay = 0.6

    raw_reply = ""
    empty_retries = 0
    error_msg: Optional[str] = None
    prompt_tokens = 0
    completion_tokens = 0

    for attempt in range(2):
        rem = deadline - time.monotonic()
        if rem <= 0.15:
            if not raw_reply and not error_msg:
                error_msg = "TimeoutError('lockstep call exceeded period budget')"
            break
        try:
            res = await asyncio.wait_for(
                client.generate_stream(prompt, model=config.model),
                timeout=rem,
            )
            raw_reply = (res.text or "").strip()
            if res.usage is not None:
                prompt_tokens += int(getattr(res.usage, "input_tokens", 0) or 0)
                completion_tokens += int(getattr(res.usage, "output_tokens", 0) or 0)
            if raw_reply:
                break
            # Empty non-error reply: allow one retry if time remains before next send.
            empty_retries += 1
        except asyncio.TimeoutError:
            error_msg = "TimeoutError('lockstep call exceeded period budget')"
            break
        except Exception as exc:
            # HTTP 429 or transport error: do NOT double-retry here; skip to next scheduled send.
            error_msg = repr(exc)
            break

    latency_s = round(time.monotonic() - t0, 3)

    try:
        log_llm_interaction(
            session_id=session_id,
            turn=call_index,
            prompt=prompt,
            response=raw_reply or None,
            command=f"lockstep:{room_id}",
            error=error_msg or (None if raw_reply else "empty reply"),
            model=config.model,
        )
    except Exception:
        pass

    plan = parse_room_plan(raw_reply, takeover_at) if raw_reply else RoomPlan(takeover_at=takeover_at, open=True)
    tel = CallTelemetry(
        model=config.model,
        latency_s=latency_s,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        empty_retries=empty_retries,
        error=error_msg,
        raw_reply=raw_reply,
    )
    return plan, tel
