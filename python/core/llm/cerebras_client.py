"""
LLM client for Cerebras — game simulator via the OpenAI-compatible API.

Chat completions at https://api.cerebras.ai/v1.

All prompts sent and responses received are logged by the orchestrator to
per-session files under llm_logs/ (never printed to console, never sent to clients).

Resilience: retries with backoff on transient errors, 5xx, and 429
(with Retry-After respect). Timeouts are configured at construction. Non-retryable
4xx (auth, bad request) fail fast. Metrics + structured events are emitted.
"""

import asyncio
import os
import random
from typing import Any, Optional

import httpx

from .base import BaseLLMClient
from .streaming import TextCallback, stream_chat_completion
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
            if isinstance(message, dict) and "content" in message:
                reasoning = message.get("reasoning")
                return message["content"] or "", reasoning if isinstance(reasoning, str) else ""
        if "content" in data:
            return data["content"], ""
        if "text" in data:
            return data["text"], ""
    raise RuntimeError(f"Could not extract text from Cerebras response: {data}")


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
    """

    provider = "cerebras"

    def __init__(
        self,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        timeout: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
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

        self.max_retries: int = int(os.getenv("CEREBRAS_MAX_RETRIES", "2"))
        self.retry_base: float = float(os.getenv("CEREBRAS_RETRY_BASE", "0.8"))

        if not self.api_key:
            raise ValueError("CEREBRAS_API_KEY environment variable is required")

        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout, connect=_CONNECT_TIMEOUT)
        )
        self.last_usage = None

    async def generate(self, prompt: str, model: Optional[str] = None) -> str:
        """Send a single user prompt and return the assistant's text response."""
        return (await self.generate_with_usage(prompt, model=model)).text

    async def generate_with_usage(self, prompt: str, model: Optional[str] = None) -> LLMResult:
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
            return LLMResult(text=text, usage=usage)

        last_err: Exception | None = None
        for attempt in range(1, max(1, self.max_retries) + 1):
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
                if retryable and attempt < self.max_retries:
                    delay = self.retry_base * (2 ** (attempt - 1))
                    if status == 429 and e.response is not None:
                        ra = e.response.headers.get("Retry-After") or e.response.headers.get("retry-after")
                        if ra:
                            try:
                                delay = max(delay, float(ra))
                            except Exception:
                                pass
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
        return {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "reasoning_effort": self.reasoning_effort,
        }

    async def generate_stream(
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
        )
        self.last_usage = result.usage
        return result

    async def close(self):
        await self._client.aclose()
