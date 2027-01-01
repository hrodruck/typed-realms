"""Model calls and strict JSON parsers for lockstep mode (main call + cheap wake-question check).

Uses Cerebras inkling-2-small, reasoning low, streaming via generate_stream, with a single
short retry policy bounded by the next scheduled send.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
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
    usage: Any = None  # full provider usage of the last attempt (reasoning, cached tokens included)
    finish_reason: Optional[str] = None
    attempts: list["CallAttempt"] = field(default_factory=list)  # one entry per provider attempt


@dataclass
class CallAttempt:
    """One provider attempt of a lockstep call, for logs and the player debug panel."""
    attempt: int
    response: str = ""
    error: Optional[str] = None
    latency_ms: float = 0.0
    usage: Any = None
    finish_reason: Optional[str] = None
    reasoning: str = ""


def _sum_usage(attempts: list[CallAttempt]) -> Any:
    """Add up usage across attempts so a retried call accounts for every attempt."""
    used = [a.usage for a in attempts if a.usage is not None]
    if not used:
        return None
    if len(used) == 1:
        return used[0]
    from core.llm.usage import LLMUsage
    return LLMUsage(
        model=str(getattr(used[0], "model", "") or ""),
        input_tokens=sum(int(getattr(u, "input_tokens", 0) or 0) for u in used),
        output_tokens=sum(int(getattr(u, "output_tokens", 0) or 0) for u in used),
        reasoning_tokens=sum(int(getattr(u, "reasoning_tokens", 0) or 0) for u in used),
        cached_tokens=sum(int(getattr(u, "cached_tokens", 0) or 0) for u in used),
    )


def _log_attempts(
    *,
    session_id: str,
    turn: int,
    prompt: str,
    command: str,
    kind: str,
    role: str,
    model: str,
    attempts: list[CallAttempt],
) -> None:
    """Log every attempt like the Timeline path: latency, usage, provider, finish reason."""
    for att in attempts:
        try:
            log_llm_interaction(
                session_id=session_id,
                turn=turn,
                prompt=prompt,
                response=att.response or None,
                command=command,
                error=att.error,
                model=model,
                kind=kind,
                latency_ms=round(att.latency_ms, 2),
                role=f"{role} · attempt {att.attempt}"
                + (f" · finish_reason={att.finish_reason}" if att.finish_reason else ""),
                usage=att.usage,
                provider="cerebras",
                reasoning=att.reasoning or None,
            )
        except Exception:
            pass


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
        extra_args = {k: v for k, v in item.items() if k not in ("at", "actor", "entry", "target", "command_id")}
        movements.append(ScheduledMovement(
            at=max(takeover_at, at), actor=actor, entry=entry, target=target, command_id=cmd_id, args=extra_args,
        ))

    events: list[ScheduledEvent] = []
    valid_kinds = {
        "set_state", "place", "remove", "mark", "clear_mark", "narrate",
        "change_room", "end", "ending_status", "message_room", "cross_room", "closing_status",
    }
    for item in data.get("events") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in valid_kinds:
            continue
        if kind == "ending_status":
            kind = "end"
        elif kind == "cross_room":
            kind = "message_room"
        try:
            at = float(item.get("at", takeover_at))
        except (TypeError, ValueError):
            at = takeover_at
        payload = {k: v for k, v in item.items() if k not in ("at", "kind")}
        events.append(ScheduledEvent(at=max(takeover_at, at), kind=kind, payload=payload))

    if isinstance(data.get("ending_status"), dict):
        events.append(ScheduledEvent(at=takeover_at, kind="end", payload=dict(data["ending_status"])))
    if "closing_status" in data and data["closing_status"] is not None:
        cs = data["closing_status"]
        if isinstance(cs, str) and cs.strip():
            events.append(ScheduledEvent(at=takeover_at, kind="closing_status", payload={"text": cs.strip()}))
        elif isinstance(cs, dict):
            events.append(ScheduledEvent(at=takeover_at, kind="closing_status", payload=dict(cs)))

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

    reasoning_raw = data.get("reasoning")
    reasoning = reasoning_raw.strip() if isinstance(reasoning_raw, str) else ""

    return RoomPlan(
        takeover_at=takeover_at,
        reasoning=reasoning,
        events=events,
        movements=movements,
        done_commands=done_commands,
        next_cutoff=next_cutoff,
        next_judgment_mode=nj_mode,
        alarm_delay_s=alarm_delay,
        watch=watch_list,
    )


def parse_wake_question_reply(raw_text: str, questions: list[str]) -> Optional[list[str]]:
    """Subset of questions answered true, or None when the reply is not a valid answers object."""
    data = extract_json_object(raw_text) if raw_text else None
    if not isinstance(data, dict):
        try:
            data = json.loads(raw_text) if raw_text else None
        except Exception:
            data = None
    if not isinstance(data, dict):
        return None
    answers = data.get("answers")
    if isinstance(answers, list):
        if len(answers) < len(questions):
            return None
        return [q for q, ans in zip(questions, answers) if ans is True]
    # Also accept {question: true/false} mapping
    if questions and not any(q in data for q in questions):
        return None
    return [q for q in questions if data.get(q) is True]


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
    attempts: list[CallAttempt] = []

    for i in range(2):
        rem = deadline - time.monotonic()
        if rem <= 0.15:
            if not raw_reply and not error_msg:
                error_msg = "TimeoutError('lockstep call exceeded period budget')"
            break
        a0 = time.monotonic()
        try:
            res = await asyncio.wait_for(
                client.generate_stream(prompt, model=config.model),
                timeout=rem,
            )
            raw_reply = (res.text or "").strip()
            if res.usage is not None:
                prompt_tokens += int(getattr(res.usage, "input_tokens", 0) or 0)
                completion_tokens += int(getattr(res.usage, "output_tokens", 0) or 0)
            attempts.append(CallAttempt(
                attempt=i + 1,
                response=raw_reply,
                error=None if raw_reply else "empty reply",
                latency_ms=(time.monotonic() - a0) * 1000.0,
                usage=res.usage,
                finish_reason=getattr(res, "finish_reason", None),
                reasoning=getattr(res, "reasoning", "") or "",
            ))
            if raw_reply:
                break
            empty_retries += 1
        except asyncio.TimeoutError:
            error_msg = "TimeoutError('lockstep call exceeded period budget')"
            attempts.append(CallAttempt(
                attempt=i + 1,
                error=error_msg,
                latency_ms=(time.monotonic() - a0) * 1000.0,
            ))
            break
        except Exception as exc:
            error_msg = repr(exc)
            attempts.append(CallAttempt(
                attempt=i + 1,
                error=error_msg,
                latency_ms=(time.monotonic() - a0) * 1000.0,
            ))
            break

    latency_s = round(time.monotonic() - t0, 3)
    if not raw_reply and not error_msg and attempts:
        error_msg = "empty reply"

    _log_attempts(
        session_id=session_id,
        turn=call_index,
        prompt=prompt,
        command=f"lockstep:{room_id}",
        kind="lockstep_main",
        role=f"lockstep · main · {room_id}",
        model=config.model,
        attempts=attempts,
    )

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
        usage=_sum_usage(attempts),
        finish_reason=attempts[-1].finish_reason if attempts else None,
        attempts=attempts,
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
        max_completion_tokens=config.question_max_completion_tokens,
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
    usage: Any = None
    finish_reason: Optional[str] = None
    reasoning = ""

    try:
        res = await asyncio.wait_for(client.generate_stream(prompt, model=config.model), timeout=2.5)
        raw_reply = (res.text or "").strip()
        usage = res.usage
        finish_reason = getattr(res, "finish_reason", None)
        reasoning = getattr(res, "reasoning", "") or ""
        if res.usage is not None:
            prompt_tokens = int(getattr(res.usage, "input_tokens", 0) or 0)
            completion_tokens = int(getattr(res.usage, "output_tokens", 0) or 0)
    except Exception as exc:
        error_msg = repr(exc)

    latency_s = round(time.monotonic() - t0, 3)

    matched: list[str] = []
    if not error_msg:
        if not raw_reply:
            error_msg = f"empty reply (finish_reason={finish_reason})"
        elif finish_reason == "length":
            error_msg = "truncated reply (finish_reason=length)"
        else:
            parsed = parse_wake_question_reply(raw_reply, questions)
            if parsed is None:
                error_msg = "invalid JSON reply"
            else:
                matched = parsed

    attempt = CallAttempt(
        attempt=1,
        response=raw_reply,
        error=error_msg,
        latency_ms=latency_s * 1000.0,
        usage=usage,
        finish_reason=finish_reason,
        reasoning=reasoning,
    )
    _log_attempts(
        session_id=session_id,
        turn=10000 + check_index,
        prompt=prompt,
        command=f"lockstep-question:{room_id}",
        kind="lockstep_question",
        role=f"lockstep · question · {room_id}",
        model=config.model,
        attempts=[attempt],
    )

    tel = CallTelemetry(
        model=config.model,
        latency_s=latency_s,
        call_type="question",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        error=error_msg,
        raw_reply=raw_reply,
        usage=usage,
        finish_reason=finish_reason,
        attempts=[attempt],
    )
    return matched, tel
