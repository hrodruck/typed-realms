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
from typing import Any, Awaitable, Callable, Optional, Union

import httpx

from .usage import LLMResult, estimate_usage, usage_from_openai_response

TextCallback = Callable[[str], Union[None, Awaitable[None]]]


async def _call(cb: Optional[TextCallback], text: str) -> None:
    if cb is None:
        return
    out = cb(text)
    if inspect.isawaitable(out):
        await out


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
) -> LLMResult:
    body = {**body, "stream": True, "stream_options": {"include_usage": True}}
    attempt = 0
    while True:
        attempt += 1
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        usage_data: dict[str, Any] = {}
        stopped = False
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
            retryable = not isinstance(e, httpx.HTTPStatusError) or status == 429 or status >= 500
            # Retry only before any reply text was shown, so a narration never restarts mid-way.
            if retryable and not text_parts and attempt < max(1, max_retries):
                await asyncio.sleep(retry_base * (2 ** (attempt - 1)) + random.uniform(0.0, 0.2))
                continue
            raise
        text = "".join(text_parts)
        reasoning = "".join(reasoning_parts)
        if usage_data:
            usage = usage_from_openai_response(usage_data, model, prompt, text, reasoning)
        else:
            usage = estimate_usage(model, prompt, text, reasoning)
        return LLMResult(text=text, usage=usage, stopped=stopped)
