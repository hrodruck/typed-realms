"""
LLM client for mercury-3 (Inception Labs) — the game simulator model.

This is the model that actually runs the game logic via the carefully crafted prompts.

All prompts sent and responses received are logged by the orchestrator to
per-session files under llm_logs/ (never printed to console, never sent to clients).

Resilience (final phase): retries with backoff on transient errors, 5xx, and 429
(with Retry-After respect). Timeouts are configured at construction. Non-retryable
4xx (auth, bad request) fail fast. Metrics + structured events are emitted.
"""

import asyncio
import json
import os
import random
from typing import Any, Optional

import httpx

from .base import BaseLLMClient

# Best-effort observability (final phase)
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
            print(f"[Mercury] {event} {f}")
    except Exception:
        pass


def _err_evt(event: str, err: BaseException | str, **f: Any) -> None:
    try:
        if log_error is not None:
            log_error(event, err, **f)
        else:
            print(f"[Mercury][err] {event}: {err} {f}")
    except Exception:
        pass

# Load .env so that even when this code is launched from an isolated
# shell (e.g. Grok Build run_terminal_command tool) the key is available
# if the user has placed MERCURY_API_KEY in python/.env next to pyproject.toml.
try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    # python-dotenv not installed or .env missing — fall back to real environment
    pass

_DEFAULT_MODEL = "mercury-3"
_VALID_REASONING_EFFORTS = frozenset({"instant", "low", "medium", "high"})
_DEFAULT_REASONING_EFFORT = "instant"
# Chat completions return the body in one shot. The read timeout is therefore
# the whole generation, and a 22k-character turn prompt regularly exceeds 30s.
_DEFAULT_TIMEOUT = 120.0
_CONNECT_TIMEOUT = 10.0


def _read_timeout(explicit: Optional[float]) -> float:
    if explicit is not None:
        return explicit
    raw = os.getenv("MERCURY_TIMEOUT", "")
    if not raw.strip():
        return _DEFAULT_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_TIMEOUT
    if value <= 0:
        return _DEFAULT_TIMEOUT
    return value


class SafetyGuardrailError(Exception):
    """Mercury refused the prompt with a content-filter 400. The turn must not apply."""


def is_content_filter_response(response: Any) -> bool:
    """True when an HTTP 400 body is Inception's content_filter guardrail."""
    if response is None or getattr(response, "status_code", 0) != 400:
        return False
    try:
        data = response.json()
    except Exception:
        data = None
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict) and str(err.get("code", "")) == "content_filter":
            return True
        try:
            blob = json.dumps(data)
        except Exception:
            blob = str(data)
    else:
        blob = ""
        try:
            blob = response.text or ""
        except Exception:
            pass
    return "content_filter" in blob


def _normalize_reasoning_effort(raw: Optional[str]) -> str:
    value = (raw or _DEFAULT_REASONING_EFFORT).strip().lower()
    if value in _VALID_REASONING_EFFORTS:
        return value
    return _DEFAULT_REASONING_EFFORT


class MercuryClient(BaseLLMClient):
    """
    Client for talking to mercury-3 from Inception Labs.

    Expects environment variables:
        MERCURY_API_URL (or falls back to a default if known)
        MERCURY_API_KEY
        MERCURY_MODEL (default mercury-3)
        MERCURY_REASONING_EFFORT (instant | low | medium | high; default instant)
        MERCURY_TIMEOUT (seconds to wait for the completion body; default 120)
    """

    def __init__(
        self,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        timeout: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
    ):
        self.api_url = api_url or os.getenv("MERCURY_API_URL", "https://api.inceptionlabs.ai/v1")
        self.api_key = api_key or os.getenv("MERCURY_API_KEY")
        self.default_model = default_model or os.getenv("MERCURY_MODEL") or _DEFAULT_MODEL
        self.timeout = _read_timeout(timeout)
        self.reasoning_effort = _normalize_reasoning_effort(
            reasoning_effort
            if reasoning_effort is not None
            else os.getenv("MERCURY_REASONING_EFFORT")
        )

        # Resilience config (final phase)
        self.max_retries: int = int(os.getenv("MERCURY_MAX_RETRIES", "2"))
        self.retry_base: float = float(os.getenv("MERCURY_RETRY_BASE", "0.8"))

        if not self.api_key:
            raise ValueError("MERCURY_API_KEY environment variable is required")

        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout, connect=_CONNECT_TIMEOUT)
        )

    async def generate(self, prompt: str, model: Optional[str] = None) -> str:
        """Send a single user prompt and return the assistant's text response.

        Retries on transient errors / 5xx / 429 (final phase). Non-retryable errors
        (e.g. 401, 400) and exhausted retries are raised so the orchestrator can log.
        """
        model = model or self.default_model

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        body = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "reasoning_effort": self.reasoning_effort,
        }

        url = f"{self.api_url.rstrip('/')}/chat/completions"

        _inc("llm_generate_calls_total", 1)
        _evt(
            "llm_generate",
            model=model,
            prompt_len=len(prompt),
            reasoning_effort=self.reasoning_effort,
            timeout_s=self.timeout,
        )

        async def _do_post() -> str:
            response = await self._client.post(url, json=body, headers=headers)
            response.raise_for_status()
            data = response.json()

            # Try common response shapes
            if "choices" in data and data["choices"]:
                choice = data["choices"][0]
                if "message" in choice and "content" in choice["message"]:
                    return choice["message"]["content"]

            # Fallbacks
            if "content" in data:
                return data["content"]
            if "text" in data:
                return data["text"]

            raise RuntimeError(f"Could not extract text from mercury response: {data}")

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
                if is_content_filter_response(e.response):
                    raise SafetyGuardrailError("content_filter") from e
                raise

            except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.WriteError) as e:
                last_err = e
                if attempt < self.max_retries:
                    delay = self.retry_base * (2 ** (attempt - 1))
                    await asyncio.sleep(delay + random.uniform(0.0, 0.2))
                    _inc("llm_retries_total", 1)
                    _evt(
                        "llm_retry",
                        attempt=attempt,
                        error_type=type(e).__name__,
                        timeout_s=self.timeout,
                    )
                    continue
                _err_evt("llm_transient_exhausted", e, attempt=attempt)
                raise

            except Exception as e:
                last_err = e
                _err_evt("llm_unexpected", e, attempt=attempt)
                raise

        # Should not reach if we always re-raise, but be defensive
        if last_err:
            _err_evt("llm_exhausted", last_err, attempts=self.max_retries)
            raise last_err
        raise RuntimeError("LLM generate failed with no error captured")

    async def close(self):
        await self._client.aclose()
