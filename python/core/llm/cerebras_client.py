"""
LLM client for Cerebras — game simulator via the OpenAI-compatible API.

Chat completions at https://api.cerebras.ai/v1.

All prompts sent and responses received are logged by the orchestrator to
per-session files under llm_logs/ (never printed to console, never sent to clients).

Resilience: retries with backoff on transient errors, 5xx, and 429
(short capped backoff for 429, ignoring longer Retry-After values). Timeouts are configured at construction. Non-retryable
4xx (auth, bad request) fail fast. Metrics + structured events are emitted.
"""

import asyncio
import math
import os
from contextlib import contextmanager
from contextvars import ContextVar
import random
from typing import Any, Optional

import httpx

from .base import BaseLLMClient
from .streaming import (
    TextCallback,
    rate_limit_attempts,
    short_rate_limit_delay,
    stream_chat_completion,
)
from .usage import LLMResult, usage_from_openai_response

try:
    from core.logging.metrics import get_metrics, log_structured, log_error
except Exception:  # pragma: no cover
    get_metrics = None  # type: ignore
    log_structured = None  # type: ignore
    log_error = None  # type: ignore


def _inc(name: str, v: int = 1) -> None:
    try:
        if get_metrics is not None:
            get_metrics().inc(name, v)
    except Exception:
        pass


def _evt(event: str, **f: Any) -> None:
    try:
        if log_structured is not None:
            log_structured(event, **f)
        else:
            print(f"[Cerebras] {event} {f}")
    except Exception:
        pass


def _err_evt(event: str, err: BaseException | str, **f: Any) -> None:
    try:
        if log_error is not None:
            log_error(event, err, **f)
        else:
            print(f"[Cerebras][err] {event}: {err} {f}")
    except Exception:
        pass


try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

_DEFAULT_MODEL = "inkling-2-small"
_DEFAULT_API_URL = "https://api.cerebras.ai/v1"
_DEFAULT_REASONING_EFFORT = "medium"
# Chat completions return the body in one shot. A full game-turn prompt
# can take a while, so the read timeout covers the whole generation.
_DEFAULT_TIMEOUT = 120.0
_CONNECT_TIMEOUT = 10.0
# Cerebras reserves input + max_completion_tokens (about 16K when unset) before a
# request runs. 12288 covers the largest observed prod inkling-2-small completion
# (7986, reasoning included) with headroom. Magic-chant medium turns have reached
# 14842, so raise this (or set 0/none to omit it) if those realms are in play.
_DEFAULT_MAX_COMPLETION_TOKENS = 12288
_MAX_PROMPT_CACHE_KEY = 1024

# Per-call policy: clients are shared between scenes and concurrent sessions.
_output_cap_retry: ContextVar[Optional[Any]] = ContextVar("cerebras_output_cap_retry", default=None)
_request_cap: ContextVar[Optional[int]] = ContextVar("cerebras_request_cap", default=None)
FIRST_TRY_OUTPUT_CAP = 7000
FULL_OUTPUT_CAP = 12288
OUTPUT_CAP_RETRY_WAIT_SECONDS = 0.8


@contextmanager
def output_cap_retry_scope(on_truncated=None):
    token = _output_cap_retry.set(on_truncated if on_truncated is not None else (lambda result: None))
    try:
        yield
    finally:
        _output_cap_retry.reset(token)


# Set per game call by the orchestrator (see prompt_cache_key_scope). A ContextVar
# keeps concurrent sessions apart even when they share the router/arrival clients.
_prompt_cache_key: ContextVar[str] = ContextVar("cerebras_prompt_cache_key", default="")


@contextmanager
def prompt_cache_key_scope(key: Optional[str]):
    """Route the Cerebras calls made inside this block with prompt_cache_key=key."""
    token = _prompt_cache_key.set((key or "").strip()[:_MAX_PROMPT_CACHE_KEY])
    try:
        yield
    finally:
        _prompt_cache_key.reset(token)


def _read_max_completion_tokens(explicit: Optional[Any]) -> Optional[int]:
    """Positive int to send; None omits the field (explicit 0 / "none")."""
    raw = explicit if explicit is not None else os.getenv("CEREBRAS_MAX_COMPLETION_TOKENS", "")
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return _DEFAULT_MAX_COMPLETION_TOKENS
        if raw.lower() == "none":
            return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return _DEFAULT_MAX_COMPLETION_TOKENS
    if value <= 0:
        return None
    return value


def _read_reasoning_effort(raw: Optional[str]) -> str:
    """Pass CEREBRAS_REASONING_EFFORT through as given (inkling-2-small values included)."""
    value = (raw or "").strip()
    return value if value else _DEFAULT_REASONING_EFFORT


def _read_timeout(explicit: Optional[float]) -> float:
    if explicit is not None:
        return explicit
    raw = os.getenv("CEREBRAS_TIMEOUT", "")
    if not raw.strip():
        return _DEFAULT_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_TIMEOUT
    if value <= 0:
        return _DEFAULT_TIMEOUT
    return value


def _extract_text(data: Any) -> tuple[str, str]:
    """Return (reply text, reasoning text) from a chat-completions body."""
    if isinstance(data, dict):
        if data.get("choices"):
            choice = data["choices"][0]
            message = choice.get("message") if isinstance(choice, dict) else None
            if isinstance(message, dict) and ("content" in message or "reasoning" in message):
                reasoning = message.get("reasoning")
                content = message.get("content")
                return content or "", reasoning if isinstance(reasoning, str) else ""
        if "content" in data:
            return data["content"], ""
        if "text" in data:
            return data["text"], ""
    raise RuntimeError(f"Could not extract text from Cerebras response: {data}")


_429_BODY_LIMIT = 500


def _log_429(response: Optional[httpx.Response]) -> None:
    """Log Retry-After and a truncated 429 body. Never logs request or auth headers."""
    retry_after = None
    body = ""
    if response is not None:
        try:
            retry_after = response.headers.get("Retry-After") or response.headers.get("retry-after")
        except Exception:
            retry_after = None
        try:
            body = (response.text or "")[:_429_BODY_LIMIT]
        except Exception:
            body = ""
    _evt("llm_429", retry_after=retry_after, body=body)


def _read_429_max_delay() -> float:
    raw = os.getenv("CEREBRAS_429_MAX_DELAY", "").strip()
    try:
        value = float(raw)
    except ValueError:
        return 5.0
    return value if math.isfinite(value) and value >= 0 else 5.0


class CerebrasClient(BaseLLMClient):
    """
    Client for the Cerebras OpenAI-compatible chat completions API.

    Expects environment variables:
        CEREBRAS_API_URL (default https://api.cerebras.ai/v1)
        CEREBRAS_API_KEY
        CEREBRAS_MODEL (default inkling-2-small)
        CEREBRAS_REASONING_EFFORT (none | minimal | low | medium | high | xhigh | max;
            default medium). Sent as reasoning_effort with no alias remapping.
        CEREBRAS_TIMEOUT (seconds to wait for the completion body; default 120)
        CEREBRAS_429_MAX_DELAY (cap in seconds on each 429 retry wait; default 5)
        CEREBRAS_MAX_COMPLETION_TOKENS (output cap, reasoning included; default 12288;
            0 or none omits it and leaves Cerebras's own default)
    """

    provider = "cerebras"

    def __init__(
        self,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        timeout: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
        max_completion_tokens: Optional[Any] = None,
        prompt_cache_key: Optional[str] = None,
    ):
        env_url = os.getenv("CEREBRAS_API_URL", "").strip()
        self.api_url = api_url or env_url or _DEFAULT_API_URL
        self.api_key = api_key or os.getenv("CEREBRAS_API_KEY")
        self.default_model = default_model or os.getenv("CEREBRAS_MODEL") or _DEFAULT_MODEL
        self.timeout = _read_timeout(timeout)
        raw_effort = (
            reasoning_effort
            if reasoning_effort is not None
            else os.getenv("CEREBRAS_REASONING_EFFORT")
        )
        self.reasoning_effort = _read_reasoning_effort(raw_effort)
        self.max_completion_tokens = _read_max_completion_tokens(max_completion_tokens)
        self.prompt_cache_key = (prompt_cache_key or "").strip()[:_MAX_PROMPT_CACHE_KEY]

        self.max_retries: int = int(os.getenv("CEREBRAS_MAX_RETRIES", "2"))
        self.retry_base: float = float(os.getenv("CEREBRAS_RETRY_BASE", "0.8"))
        self.rate_limit_max_delay: float = _read_429_max_delay()

        if not self.api_key:
            raise ValueError("CEREBRAS_API_KEY environment variable is required")

        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout, connect=_CONNECT_TIMEOUT)
        )
        self.last_usage = None

    async def generate(self, prompt: str, model: Optional[str] = None) -> str:
        """Send a single user prompt and return the assistant's text response."""
        return (await self.generate_with_usage(prompt, model=model)).text

    async def _call_with_output_cap_retry(self, call) -> LLMResult:
        on_truncated = _output_cap_retry.get()
        if on_truncated is None:
            return await call()
        token = _request_cap.set(FIRST_TRY_OUTPUT_CAP)
        try:
            result = await call()
            if result.finish_reason != "length" or result.stopped:
                return result
            on_truncated(result)
            _inc("llm_retries_total", 1)
            _evt("llm_output_cap_retry", first_cap=FIRST_TRY_OUTPUT_CAP, retry_cap=FULL_OUTPUT_CAP)
            await asyncio.sleep(OUTPUT_CAP_RETRY_WAIT_SECONDS)
            _request_cap.set(FULL_OUTPUT_CAP)
            return await call()
        finally:
            _request_cap.reset(token)

    async def generate_with_usage(self, prompt: str, model: Optional[str] = None) -> LLMResult:
        return await self._call_with_output_cap_retry(lambda: self._generate_with_usage_once(prompt, model))

    async def _generate_with_usage_once(self, prompt: str, model: Optional[str] = None) -> LLMResult:
        """Like generate(), but also return token usage (estimated if the API omits it)."""
        self.last_usage = None
        model = model or self.default_model

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        body = self._body(model, prompt)
        url = f"{self.api_url.rstrip('/')}/chat/completions"

        _inc("llm_generate_calls_total", 1)
        _evt(
            "llm_generate",
            model=model,
            prompt_len=len(prompt),
            reasoning_effort=self.reasoning_effort,
        )

        async def _do_post() -> LLMResult:
            response = await self._client.post(url, json=body, headers=headers)
            response.raise_for_status()
            data = response.json()
            text, reasoning = _extract_text(data)
            usage = usage_from_openai_response(data, model, prompt, text, reasoning)
            choices = data.get("choices") if isinstance(data, dict) else None
            finish_reason = choices[0].get("finish_reason") if choices else (
                data.get("finish_reason") if isinstance(data, dict) else None
            )
            return LLMResult(text=text, usage=usage, finish_reason=finish_reason, reasoning=reasoning)

        last_err: Exception | None = None
        rate_attempts = rate_limit_attempts(self.max_retries, True)
        for attempt in range(1, max(1, self.max_retries, rate_attempts) + 1):
            try:
                result = await _do_post()
                if attempt > 1:
                    _inc("llm_retries_succeeded_total", 1)
                self.last_usage = result.usage
                return result
            except httpx.HTTPStatusError as e:
                last_err = e
                status = e.response.status_code if e.response is not None else 0
                _inc(f"llm_status_{status}", 1)

                retryable = status == 429 or status >= 500
                attempts = rate_attempts if status == 429 else self.max_retries
                if status == 429:
                    _log_429(e.response)
                if retryable and attempt < attempts:
                    if status == 429:
                        delay = short_rate_limit_delay(attempt, self.retry_base, self.rate_limit_max_delay)
                        await asyncio.sleep(min(self.rate_limit_max_delay, delay + random.uniform(0.0, 0.2)))
                    else:
                        delay = self.retry_base * (2 ** (attempt - 1))
                        await asyncio.sleep(delay + random.uniform(0.0, 0.2))
                    _inc("llm_retries_total", 1)
                    _evt("llm_retry", attempt=attempt, status=status, delay=round(delay, 2))
                    continue

                _err_evt("llm_http_error", e, attempt=attempt, status=status, retryable=retryable)
                raise

            except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.WriteError) as e:
                last_err = e
                if attempt < self.max_retries:
                    delay = self.retry_base * (2 ** (attempt - 1))
                    await asyncio.sleep(delay + random.uniform(0.0, 0.2))
                    _inc("llm_retries_total", 1)
                    _evt("llm_retry", attempt=attempt, error_type=type(e).__name__)
                    continue
                _err_evt("llm_transient_exhausted", e, attempt=attempt)
                raise

            except Exception as e:
                last_err = e
                _err_evt("llm_unexpected", e, attempt=attempt)
                raise

        if last_err:
            _err_evt("llm_exhausted", last_err, attempts=self.max_retries)
            raise last_err
        raise RuntimeError("LLM generate failed with no error captured")

    def _body(self, model: str, prompt: str) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "reasoning_effort": self.reasoning_effort,
        }
        cap = _request_cap.get()
        if cap is None:
            cap = self.max_completion_tokens
        if cap is not None:
            body["max_completion_tokens"] = cap
        cache_key = self.prompt_cache_key or _prompt_cache_key.get()
        if cache_key:
            body["prompt_cache_key"] = cache_key[:_MAX_PROMPT_CACHE_KEY]
        return body

    async def generate_stream(
        self,
        prompt: str,
        model: Optional[str] = None,
        *,
        on_text: Optional[TextCallback] = None,
        should_stop: Optional[Any] = None,
        on_stop: Optional[Any] = None,
    ) -> LLMResult:
        kwargs = {"on_text": on_text, "should_stop": should_stop}
        if on_stop is not None:
            kwargs["on_stop"] = on_stop
        return await self._call_with_output_cap_retry(
            lambda: self._generate_stream_once(prompt, model, **kwargs)
        )

    async def _generate_stream_once(
        self,
        prompt: str,
        model: Optional[str] = None,
        *,
        on_text: Optional[TextCallback] = None,
        should_stop: Optional[Any] = None,
        on_stop: Optional[Any] = None,
    ) -> LLMResult:
        """Streamed generate_with_usage for game turns (see core.llm.streaming)."""
        model = model or self.default_model
        body = self._body(model, prompt)
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        url = f"{self.api_url.rstrip('/')}/chat/completions"
        _inc("llm_generate_calls_total", 1)
        _evt(
            "llm_generate",
            model=model,
            prompt_len=len(prompt),
            reasoning_effort=self.reasoning_effort,
            stream=True,
        )
        self.last_usage = None
        result = await stream_chat_completion(
            self._client, url, headers, body, model=model, prompt=prompt, on_text=on_text,
            should_stop=should_stop, on_stop=on_stop,
            max_retries=self.max_retries, retry_base=self.retry_base,
            rate_limit_max_delay=self.rate_limit_max_delay,
            on_rate_limit=_log_429,
        )
        self.last_usage = result.usage
        return result

    async def close(self):
        await self._client.aclose()
