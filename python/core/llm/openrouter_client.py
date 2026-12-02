"""
LLM client for OpenRouter — game simulator via Mercury 3.

OpenAI-compatible chat completions at https://openrouter.ai/api/v1.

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
            print(f"[OpenRouter] {event} {f}")
    except Exception:
        pass


def _err_evt(event: str, err: BaseException | str, **f: Any) -> None:
    try:
        if log_error is not None:
            log_error(event, err, **f)
        else:
            print(f"[OpenRouter][err] {event}: {err} {f}")
    except Exception:
        pass


try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

_DEFAULT_MODEL = "inception/mercury-3"
_DEFAULT_API_URL = "https://openrouter.ai/api/v1"
_VALID_REASONING_EFFORTS = frozenset({"instant", "low", "medium", "high"})
_DEFAULT_REASONING_EFFORT = "instant"


def _normalize_reasoning_effort(raw: Optional[str]) -> str:
    value = (raw or _DEFAULT_REASONING_EFFORT).strip().lower()
    if value in _VALID_REASONING_EFFORTS:
        return value
    return _DEFAULT_REASONING_EFFORT


# Meta Muse Ember (meta/muse-ember): reasoning is mandatory and the API default is
# "max" (slow). OpenRouter's unified `reasoning.effort` accepts these values for it
# (https://openrouter.ai/api/v1/models, reasoning.supported_efforts).
_MUSE_EMBER_PREFIX = "meta/muse-ember"
_MUSE_EMBER_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max")
_MUSE_EMBER_DEFAULT_EFFORT = "low"
# Mercury-style values that Ember does not accept map to its lowest effort.
_MUSE_EMBER_ALIASES = {"instant": "minimal", "none": "minimal"}


def _muse_ember_effort(raw: Optional[str]) -> str:
    value = (raw or "").strip().lower()
    if not value:
        return _MUSE_EMBER_DEFAULT_EFFORT
    value = _MUSE_EMBER_ALIASES.get(value, value)
    return value if value in _MUSE_EMBER_EFFORTS else _MUSE_EMBER_DEFAULT_EFFORT


def _is_muse_ember(model: str) -> bool:
    return (model or "").strip().lower().startswith(_MUSE_EMBER_PREFIX)


# Anthropic models (e.g. anthropic/claude-haiku-5.5) take reasoning.effort; "none" turns
# thinking off. Mercury-style instant/minimal map to none.
_ANTHROPIC_PREFIX = "anthropic/"
_ANTHROPIC_EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
_ANTHROPIC_ALIASES = {"instant": "none", "minimal": "none"}


def _anthropic_effort(raw: Optional[str]) -> str:
    value = (raw or "").strip().lower()
    value = _ANTHROPIC_ALIASES.get(value, value)
    return value if value in _ANTHROPIC_EFFORTS else "none"


def _is_anthropic(model: str) -> bool:
    return (model or "").strip().lower().startswith(_ANTHROPIC_PREFIX)


# Game-turn prompts put the static instructions and level Rules first and the live state
# (Objects, Grid, Command, RandomData) after this line (see core.prompts.prompt_builder).
# Most OpenRouter providers cache prefixes on their own; Anthropic needs a cache_control
# breakpoint, so its prompt is sent as two text blocks with the breakpoint on the first.
_CACHE_SPLIT_MARKER = "\n- Object Names:"


def _user_content(model: str, prompt: str) -> Any:
    if _is_anthropic(model):
        cut = prompt.find(_CACHE_SPLIT_MARKER)
        if cut > 0:
            return [
                {"type": "text", "text": prompt[:cut], "cache_control": {"type": "ephemeral"}},
                {"type": "text", "text": prompt[cut:]},
            ]
    return prompt


class OpenRouterClient(BaseLLMClient):
    """
    Client for the OpenRouter chat completions API (Mercury 3).

    Expects environment variables:
        OPEN_ROUTER_API_URL (default https://openrouter.ai/api/v1)
        OPEN_ROUTER_API_KEY
        OPEN_ROUTER_MODEL (default inception/mercury-3)
        OPEN_ROUTER_REASONING_EFFORT (instant | low | medium | high; default instant)
            For meta/muse-ember: minimal | low | medium | high | xhigh | max
            (default low; instant maps to minimal), sent as reasoning.effort.

    Instant is Inception's lowest reasoning_effort. OpenRouter's unified effort
    list for this model is high, medium, low, and none, so Instant is sent as
    the provider field reasoning_effort, which this endpoint accepts.
    """

    provider = "openrouter"

    def __init__(
        self,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        timeout: float = 90.0,
        reasoning_effort: Optional[str] = None,
        provider_order: Optional[list[str]] = None,
        allow_fallbacks: Optional[bool] = None,
    ):
        self.api_url = api_url or os.getenv("OPEN_ROUTER_API_URL", _DEFAULT_API_URL)
        self.api_key = api_key or os.getenv("OPEN_ROUTER_API_KEY")
        self.default_model = (
            default_model
            or os.getenv("OPEN_ROUTER_MODEL")
            or _DEFAULT_MODEL
        )
        self.timeout = timeout
        raw_effort = (
            reasoning_effort
            if reasoning_effort is not None
            else os.getenv("OPEN_ROUTER_REASONING_EFFORT")
        )
        self.reasoning_effort = _normalize_reasoning_effort(raw_effort)
        self.muse_ember_effort = _muse_ember_effort(raw_effort)
        self.anthropic_effort = _anthropic_effort(raw_effort)
        # Optional OpenRouter provider pinning (provider.order / provider.allow_fallbacks).
        self.provider_order = [p.strip() for p in (provider_order or []) if p and p.strip()]
        self.allow_fallbacks = allow_fallbacks

        self.max_retries: int = int(os.getenv("OPEN_ROUTER_MAX_RETRIES", "2"))
        self.retry_base: float = float(os.getenv("OPEN_ROUTER_RETRY_BASE", "0.8"))

        if not self.api_key:
            raise ValueError("OPEN_ROUTER_API_KEY environment variable is required")

        self._client = httpx.AsyncClient(timeout=timeout)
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

        body, effort = self._body(model, prompt)
        url = f"{self.api_url.rstrip('/')}/chat/completions"

        _inc("llm_generate_calls_total", 1)
        _evt(
            "llm_generate",
            model=model,
            prompt_len=len(prompt),
            reasoning_effort=effort,
        )

        def _extract(data: Any) -> str:
            if "choices" in data and data["choices"]:
                choice = data["choices"][0]
                if "message" in choice and "content" in choice["message"]:
                    return choice["message"]["content"] or ""

            if "content" in data:
                return data["content"]
            if "text" in data:
                return data["text"]

            raise RuntimeError(f"Could not extract text from OpenRouter response: {data}")

        async def _do_post() -> LLMResult:
            response = await self._client.post(url, json=body, headers=headers)
            response.raise_for_status()
            data = response.json()
            text = _extract(data)
            return LLMResult(text=text, usage=usage_from_openai_response(data, model, prompt, text))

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

    def _body(self, model: str, prompt: str) -> tuple[dict[str, Any], str]:
        body: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": _user_content(model, prompt)}],
        }
        if _is_muse_ember(model):
            effort = self.muse_ember_effort
            body["reasoning"] = {"effort": effort}
        elif _is_anthropic(model):
            effort = self.anthropic_effort
            body["reasoning"] = {"effort": effort}
        else:
            effort = self.reasoning_effort
            body["reasoning_effort"] = effort
        if self.provider_order:
            provider: dict[str, Any] = {"order": list(self.provider_order)}
            if self.allow_fallbacks is not None:
                provider["allow_fallbacks"] = bool(self.allow_fallbacks)
            body["provider"] = provider
        return body, effort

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
        body, effort = self._body(model, prompt)
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        url = f"{self.api_url.rstrip('/')}/chat/completions"
        _inc("llm_generate_calls_total", 1)
        _evt("llm_generate", model=model, prompt_len=len(prompt), reasoning_effort=effort, stream=True)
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
