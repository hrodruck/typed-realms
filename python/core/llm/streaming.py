"""Streamed OpenAI-style chat completions (Celeris and OpenRouter both speak this SSE format).

on_text(text_so_far) is called as reply text arrives (reasoning deltas are not part of it).
should_stop(text_so_far) -> True cuts the reply text there (the router's escalation cut);
the result then carries stopped=True and whatever text had arrived. The stream is still
read until the provider's usage chunk (or [DONE]) so token counts are not lost. on_stop
is called once when the cut happens, so a caller can start other work during that drain.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import random
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Awaitable, Callable, Mapping, Optional, Union

import httpx

from .usage import LLMResult, estimate_usage, usage_from_openai_response

TextCallback = Callable[[str], Union[None, Awaitable[None]]]

# A Retry-After longer than this is capped so a request never hangs indefinitely.
RETRY_AFTER_CAP_SECONDS = 30.0
RETRY_JITTER_SECONDS = 0.2


async def _call(cb: Optional[TextCallback], text: str) -> None:
    if cb is None:
        return
    out = cb(text)
    if inspect.isawaitable(out):
        await out


def parse_retry_after_seconds(
    headers: Optional[Mapping[str, Any]],
    *,
    now: Optional[datetime] = None,
) -> Optional[float]:
    """Seconds to wait from a Retry-After header (delta-seconds or HTTP-date).

    Returns None when the header is absent or cannot be parsed. A date in the
    past yields 0.
    """
    if headers is None:
        return None
    raw = None
    try:
        raw = headers.get("Retry-After") or headers.get("retry-after")
    except Exception:
        return None
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        return max(0.0, seconds)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, OverflowError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return max(0.0, (when - current).total_seconds())


CEREBRAS_429_ATTEMPTS = 4


def rate_limit_attempts(max_retries: int, enabled: bool) -> int:
    # Total attempts allowed for a 429; disabled retries stay disabled.
    if enabled and max_retries > 1:
        return max(max_retries, CEREBRAS_429_ATTEMPTS)
    return max_retries


def short_rate_limit_delay(attempt: int, retry_base: float, cap: float) -> float:
    # Short exponential backoff for 429, independent of Retry-After.
    return min(max(0.0, retry_base * (2 ** (max(1, attempt) - 1))), cap)


def retry_sleep_seconds(
    *,
    attempt: int,
    retry_base: float,
    status: int = 0,
    headers: Optional[Mapping[str, Any]] = None,
    cap: float = RETRY_AFTER_CAP_SECONDS,
    jitter: float = RETRY_JITTER_SECONDS,
) -> float:
    """Backoff before the next try: Retry-After on 429 when present, else exponential.

    The wait is at least the parsed Retry-After (and at least the exponential
    delay), then capped, plus a little jitter.
    """
    delay = retry_base * (2 ** (max(1, attempt) - 1))
    if status == 429:
        retry_after = parse_retry_after_seconds(headers)
        if retry_after is not None:
            delay = max(delay, retry_after)
    delay = min(max(0.0, delay), cap)
    return delay + random.uniform(0.0, max(0.0, jitter))


async def stream_chat_completion(
    http: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    *,
    model: str,
    prompt: str,
    on_text: Optional[TextCallback] = None,
    should_stop: Optional[Callable[[str], bool]] = None,
    on_stop: Optional[TextCallback] = None,
    max_retries: int = 2,
    retry_base: float = 0.8,
    rate_limit_max_delay: Optional[float] = None,
    on_rate_limit: Optional[Callable[[httpx.Response], None]] = None,
) -> LLMResult:
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    attempt = 0
    while True:
        attempt += 1
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        usage_data: dict[str, Any] = {}
        stopped = False
        finish_reason = None
        try:
            async with http.stream("POST", url, json=body, headers=headers) as response:
                if response.status_code >= 400:
                    await response.aread()
                    response.raise_for_status()
                async for line in response.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except ValueError:
                        continue
                    if isinstance(chunk.get("usage"), dict):
                        usage_data = {"usage": chunk["usage"], "model": chunk.get("model") or model}
                    for choice in chunk.get("choices") or []:
                        if choice.get("finish_reason"):
                            finish_reason = choice.get("finish_reason")
                        delta = choice.get("delta") or {}
                        if isinstance(delta.get("reasoning"), str):
                            reasoning_parts.append(delta["reasoning"])
                        content = delta.get("content")
                        if stopped or not (isinstance(content, str) and content):
                            continue
                        text_parts.append(content)
                        text = "".join(text_parts)
                        await _call(on_text, text)
                        if should_stop is not None and should_stop(text):
                            stopped = True
                            await _call(on_stop, text)
        except (httpx.HTTPStatusError, httpx.TimeoutException, httpx.ConnectError, httpx.ReadError,
                httpx.WriteError, httpx.RemoteProtocolError) as e:
            status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) and e.response is not None else 0
            if status == 429 and on_rate_limit is not None and e.response is not None:
                try:
                    on_rate_limit(e.response)
                except Exception:
                    pass
            retryable = not isinstance(e, httpx.HTTPStatusError) or status == 429 or status >= 500
            # Retry only before any reply text was shown, so a narration never restarts mid-way.
            short_rate_limit = status == 429 and rate_limit_max_delay is not None
            attempts = rate_limit_attempts(max_retries, short_rate_limit)
            if retryable and not text_parts and attempt < max(1, attempts):
                resp_headers = e.response.headers if isinstance(e, httpx.HTTPStatusError) and e.response is not None else None
                if short_rate_limit:
                    delay = short_rate_limit_delay(attempt, retry_base, rate_limit_max_delay)
                    delay = min(rate_limit_max_delay, delay + random.uniform(0.0, RETRY_JITTER_SECONDS))
                else:
                    delay = retry_sleep_seconds(
                        attempt=attempt,
                        retry_base=retry_base,
                        status=status,
                        headers=resp_headers,
                    )
                await asyncio.sleep(delay)
                continue
            raise
        text = "".join(text_parts)
        reasoning = "".join(reasoning_parts)
        if usage_data:
            usage = usage_from_openai_response(usage_data, model, prompt, text, reasoning)
        else:
            usage = estimate_usage(model, prompt, text, reasoning)
        return LLMResult(text=text, usage=usage, stopped=stopped, finish_reason=finish_reason)
