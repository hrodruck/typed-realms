"""Model calls and strict JSON parsers for lockstep mode (main call + cheap wake-question check).

Uses Cerebras inkling-2-small, reasoning low, streaming via generate_stream, with a single
short retry policy bounded by the next scheduled send.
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
    call_type: str = "main"  # "main" | "question"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    empty_retries: int = 0
    error: Optional[str] = None
    raw_reply: str = ""


def _parse_next_judgment(raw: Any) -> tuple[str, Optional[float]]:
    """Parse next_judgment: 'now' | <seconds> | 'never'. Safe default when missing: ('now', None)."""
    if raw is None:
        return ("now", None)
    if isinstance(raw, bool):
        return ("now", None)
    if isinstance(raw, (int, float)):
        v = float(raw)
        return ("after", v) if v > 0 else ("now", None)
    text = str(raw).strip().lower()
    if not text or text == "now":
        return ("now", None)
    if text == "never":
        return ("never", None)
    try:
        v = float(text)
        return ("after", v) if v > 0 else ("now", None)
    except ValueError:
        return ("now", None)


def parse_room_plan(raw_text: str, takeover_at: float) -> RoomPlan:
    """Parse strict JSON model output into a RoomPlan. Zero string-matching on narration."""
    data = extract_json_object(raw_text) if raw_text else None
    if not isinstance(data, dict):
        try:
            data = json.loads(raw_text)
        except Exception:
            data = {}
    if not isinstance(data, dict):
        return RoomPlan(takeover_at=takeover_at, next_judgment_mode="now")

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

    nj_mode, alarm_delay = _parse_next_judgment(data.get("next_judgment"))

    watch_list: Optional[list[str]] = None
    if "watch" in data and isinstance(data["watch"], list):
        watch_list = [str(q).strip() for q in data["watch"] if str(q).strip()]

    return RoomPlan(
        takeover_at=takeover_at,
        events=events,
        movements=movements,
        done_commands=done_commands,
        next_cutoff=next_cutoff,
        next_judgment_mode=nj_mode,
        alarm_delay_s=alarm_delay,
        watch=watch_list,
    )


def parse_wake_question_answers(raw_text: str, questions: list[str]) -> list[str]:
    """Return the subset of questions answered true from strict JSON {"answers": [bool, ...]}."""
    data = extract_json_object(raw_text) if raw_text else None
    if not isinstance(data, dict):
        try:
            data = json.loads(raw_text)
        except Exception:
            data = {}
    if not isinstance(data, dict):
        return []
    answers = data.get("answers")
    if isinstance(answers, list):
        return [q for q, ans in zip(questions, answers) if ans is True]
    # Also accept {question: true/false} mapping
    return [q for q in questions if data.get(q) is True]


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
    """Run one streamed main lockstep call bounded by timeout_s (<= P)."""
    t0 = time.monotonic()
    if use_mock:
        plan = RoomPlan(takeover_at=takeover_at, next_judgment_mode="never")
        return plan, CallTelemetry(model="mock", latency_s=0.0, call_type="main")

    budget_s = float(timeout_s) if timeout_s is not None and timeout_s > 0 else float(config.period_s)
    deadline = t0 + budget_s

    client = CerebrasClient(
        default_model=config.model,
        reasoning_effort=config.reasoning_effort,
        max_completion_tokens=config.max_completion_tokens,
        timeout=max(1.0, budget_s),
        prompt_cache_key=f"lockstep:{room_id}",
    )
    client.max_retries = 1
    client.retry_base = 0.35
    client.rate_limit_max_delay = 0.6

    raw_reply = ""
    empty_retries = 0
    error_msg: Optional[str] = None
    prompt_tokens = 0
    completion_tokens = 0

    for _ in range(2):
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
            empty_retries += 1
        except asyncio.TimeoutError:
            error_msg = "TimeoutError('lockstep call exceeded period budget')"
            break
        except Exception as exc:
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

    plan = parse_room_plan(raw_reply, takeover_at) if raw_reply else RoomPlan(takeover_at=takeover_at, next_judgment_mode="now")
    tel = CallTelemetry(
        model=config.model,
        latency_s=latency_s,
        call_type="main",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        empty_retries=empty_retries,
        error=error_msg,
        raw_reply=raw_reply,
    )
    return plan, tel


async def run_wake_question_check(
    *,
    session_id: str,
    room_id: str,
    check_index: int,
    prompt: str,
    questions: list[str],
    config: LockstepConfig,
    use_mock: bool = False,
) -> tuple[list[str], CallTelemetry]:
    """Cheap dormant yes/no question check (no Behaviors, low max_completion_tokens)."""
    t0 = time.monotonic()
    if use_mock:
        return [], CallTelemetry(model="mock", latency_s=0.0, call_type="question")

    client = CerebrasClient(
        default_model=config.model,
        reasoning_effort="low",
        max_completion_tokens=256,
        timeout=2.5,
        prompt_cache_key=f"lockstep-q:{room_id}",
    )
    client.max_retries = 1
    client.retry_base = 0.25
    client.rate_limit_max_delay = 0.4

    raw_reply = ""
    error_msg: Optional[str] = None
    prompt_tokens = 0
    completion_tokens = 0

    try:
        res = await asyncio.wait_for(client.generate_stream(prompt, model=config.model), timeout=2.5)
        raw_reply = (res.text or "").strip()
        if res.usage is not None:
            prompt_tokens = int(getattr(res.usage, "input_tokens", 0) or 0)
            completion_tokens = int(getattr(res.usage, "output_tokens", 0) or 0)
    except Exception as exc:
        error_msg = repr(exc)

    latency_s = round(time.monotonic() - t0, 3)

    try:
        log_llm_interaction(
            session_id=session_id,
            turn=10000 + check_index,
            prompt=prompt,
            response=raw_reply or None,
            command=f"lockstep-question:{room_id}",
            error=error_msg,
            model=config.model,
        )
    except Exception:
        pass

    matched = parse_wake_question_answers(raw_reply, questions) if raw_reply else []
    tel = CallTelemetry(
        model=config.model,
        latency_s=latency_s,
        call_type="question",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        error=error_msg,
        raw_reply=raw_reply,
    )
    return matched, tel
