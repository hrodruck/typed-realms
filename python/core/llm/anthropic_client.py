"""
LLM client for Claude Sonnet 5 (Anthropic) — used by the Godot /sessions turn loop.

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
            print(f"[Anthropic] {event} {f}")
    except Exception:
        pass


def _err_evt(event: str, err: BaseException | str, **f: Any) -> None:
    try:
        if log_error is not None:
            log_error(event, err, **f)
        else:
            print(f"[Anthropic][err] {event}: {err} {f}")
    except Exception:
        pass


try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

_VALID_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
_DEFAULT_EFFORT = "high"
_DEFAULT_MAX_TOKENS = 8192
_ANTHROPIC_VERSION = "2023-06-01"


def _normalize_effort(raw: Optional[str]) -> str:
    value = (raw or _DEFAULT_EFFORT).strip().lower()
    if value in _VALID_EFFORTS:
        return value
    return _DEFAULT_EFFORT


def _extract_text(data: dict[str, Any]) -> str:
    content = data.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str):
                    return text

    raise RuntimeError(f"Could not extract text from Anthropic response: {data}")


class AnthropicClient(BaseLLMClient):
    """
    Client for the Anthropic Messages API (Claude Sonnet 5).

    Expects environment variables:
        ANTHROPIC_API_URL (default https://api.anthropic.com/v1)
        ANTHROPIC_API_KEY
        ANTHROPIC_EFFORT (low | medium | high | xhigh | max; default high)
        ANTHROPIC_MAX_TOKENS (default 8192)
    """

    def __init__(
        self,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        default_model: str = "claude-sonnet-5",
        timeout: float = 90.0,
        max_tokens: Optional[int] = None,
        effort: Optional[str] = None,
    ):
        self.api_url = api_url or os.getenv("ANTHROPIC_API_URL", "https://api.anthropic.com/v1")
        self.api_key = api_key or os.getenv("ANTHROPIC_API_KEY")
        self.default_model = default_model
        self.timeout = timeout
        self.max_tokens = max_tokens or int(os.getenv("ANTHROPIC_MAX_TOKENS", str(_DEFAULT_MAX_TOKENS)))
        self.effort = _normalize_effort(
            effort if effort is not None else os.getenv("ANTHROPIC_EFFORT")
        )

        self.max_retries: int = int(os.getenv("ANTHROPIC_MAX_RETRIES", "2"))
        self.retry_base: float = float(os.getenv("ANTHROPIC_RETRY_BASE", "0.8"))

        if not self.api_key:
            raise ValueError("ANTHROPIC_API_KEY environment variable is required")

        self._client = httpx.AsyncClient(timeout=timeout)

    async def generate(self, prompt: str, model: Optional[str] = None) -> str:
        """Send a single user prompt and return the assistant's text response."""
        model = model or self.default_model

        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": _ANTHROPIC_VERSION,
            "content-type": "application/json",
        }

        body = {
            "model": model,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            "output_config": {"effort": self.effort},
        }

        url = f"{self.api_url.rstrip('/')}/messages"

        _inc("llm_generate_calls_total", 1)
        _evt(
            "llm_generate",
            model=model,
            prompt_len=len(prompt),
            effort=self.effort,
            max_tokens=self.max_tokens,
        )

        async def _do_post() -> str:
            response = await self._client.post(url, json=body, headers=headers)
            response.raise_for_status()
            data = response.json()
            return _extract_text(data)

        last_err: Exception | None = None
        for attempt in range(1, max(1, self.max_retries) + 1):
            try:
                text = await _do_post()
                if attempt > 1:
                    _inc("llm_retries_succeeded_total", 1)
                return text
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

    async def close(self):
        await self._client.aclose()