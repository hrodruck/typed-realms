"""
LLM client for Celeris-1 — a fast OpenAI-compatible diffusion LLM.

Used as a game-simulator backend via LLM_PROVIDER=celeris.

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
            print(f"[Celeris] {event} {f}")
    except Exception:
        pass


def _err_evt(event: str, err: BaseException | str, **f: Any) -> None:
    try:
        if log_error is not None:
            log_error(event, err, **f)
        else:
            print(f"[Celeris][err] {event}: {err} {f}")
    except Exception:
        pass


try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

_DEFAULT_MODEL = "celeris-1-magnus"
_DEFAULT_API_URL = "https://inference.celeris.ai/celeris-1-magnus/v1"
# The model name is part of the URL path and must match the body `model` field.
# celeris-1.1-decision is the one exception: the path segment is celeris-1-decision.
_MODEL_PATH_SEGMENTS = {"celeris-1.1-decision": "celeris-1-decision"}
# Chat completions return the body in one shot. A full game-turn prompt
# can take a while, so the read timeout covers the whole generation.
_DEFAULT_TIMEOUT = 120.0
_CONNECT_TIMEOUT = 10.0
# The API defaults to 2048, which can truncate a full game-turn response.
# celeris-1-magnus rejects max_tokens above 16384 with HTTP 400.
_DEFAULT_MAX_TOKENS = 16384
_MAGNUS_MAX_TOKENS = 16384
# Magnus accepts reasoning_effort low | medium | xhigh while thinking is on (API default low).
# celeris-1 has a single reasoning mode, so reasoning_effort is never sent for it
# (https://docs.celeris.ai/making-requests#reasoning).
_MAGNUS_EFFORTS = ("low", "medium", "xhigh")
_DEFAULT_REASONING_EFFORT = "low"


def _is_magnus(model: str) -> bool:
    return (model or "").strip().lower().startswith("celeris-1-magnus")


def _read_reasoning_effort() -> str:
    raw = os.getenv("CELERIS_REASONING_EFFORT", "").strip().lower()
    return raw if raw in _MAGNUS_EFFORTS else _DEFAULT_REASONING_EFFORT


def _read_thinking() -> bool:
    raw = os.getenv("CELERIS_THINKING", "").strip().lower()
    return raw not in ("off", "false", "0", "no")


def api_url_for_model(model: str) -> str:
    """Inference URL for a Celeris model (the model name is part of the path)."""
    segment = _MODEL_PATH_SEGMENTS.get(model, model)
    return f"https://inference.celeris.ai/{segment}/v1"


_api_url_for_model = api_url_for_model


def _extract_text(data: Any) -> tuple[str, str]:
    """Return (reply text, reasoning text) from a chat-completions body."""
    if isinstance(data, dict):
        if data.get("choices"):
            choice = data["choices"][0]
            message = choice.get("message") if isinstance(choice, dict) else None
            if isinstance(message, dict) and "content" in message:
                reasoning = message.get("reasoning")
                return message["content"], reasoning if isinstance(reasoning, str) else ""
        if "content" in data:
            return data["content"], ""
        if "text" in data:
            return data["text"], ""
    raise RuntimeError(f"Could not extract text from Celeris response: {data}")


def _read_timeout(explicit: Optional[float]) -> float:
    if explicit is not None:
        return explicit
    raw = os.getenv("CELERIS_TIMEOUT", "")
    if not raw.strip():
        return _DEFAULT_TIMEOUT
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_TIMEOUT
    if value <= 0:
        return _DEFAULT_TIMEOUT
    return value


class CelerisClient(BaseLLMClient):
    """
    Client for the Celeris-1 OpenAI-compatible chat completions API.

    Expects environment variables:
        CELERIS_API_URL (default derived from the model:
            https://inference.celeris.ai/<model>/v1)
        CELERIS_API_KEY
        CELERIS_MODEL (default celeris-1-magnus)
        CELERIS_TIMEOUT (seconds to wait for the completion body; default 120)
        CELERIS_MAX_TOKENS (completion budget; default 16384)
        CELERIS_REASONING_EFFORT (Magnus only: low | medium | xhigh; default low)
        CELERIS_THINKING (Magnus only: on | off; default on. off sends
            chat_template_kwargs.enable_thinking=false for the fastest replies)
    """

    provider = "celeris"

    def __init__(
        self,
        api_url: Optional[str] = None,
        api_key: Optional[str] = None,
        default_model: Optional[str] = None,
        timeout: Optional[float] = None,
        reasoning_effort: Optional[str] = None,
        thinking: Optional[bool] = None,
    ):
        self.api_key = api_key or os.getenv("CELERIS_API_KEY")
        self.default_model = default_model or os.getenv("CELERIS_MODEL") or _DEFAULT_MODEL
        env_url = os.getenv("CELERIS_API_URL", "").strip()
        self.api_url = api_url or env_url or _api_url_for_model(self.default_model)
        self.timeout = _read_timeout(timeout)
        raw_max = os.getenv("CELERIS_MAX_TOKENS", "")
        try:
            self.max_tokens = int(raw_max) if raw_max.strip() else _DEFAULT_MAX_TOKENS
        except ValueError:
            self.max_tokens = _DEFAULT_MAX_TOKENS
        if self.max_tokens <= 0:
            self.max_tokens = _DEFAULT_MAX_TOKENS
        if _is_magnus(self.default_model) and self.max_tokens > _MAGNUS_MAX_TOKENS:
            self.max_tokens = _MAGNUS_MAX_TOKENS

        if reasoning_effort is not None:
            raw_effort = reasoning_effort.strip().lower()
            self.reasoning_effort = (
                raw_effort if raw_effort in _MAGNUS_EFFORTS else _DEFAULT_REASONING_EFFORT
            )
        else:
            self.reasoning_effort = _read_reasoning_effort()
        self.thinking = _read_thinking() if thinking is None else bool(thinking)

        self.max_retries: int = int(os.getenv("CELERIS_MAX_RETRIES", "2"))
        self.retry_base: float = float(os.getenv("CELERIS_RETRY_BASE", "0.8"))

        if not self.api_key:
            raise ValueError("CELERIS_API_KEY environment variable is required")

        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout, connect=_CONNECT_TIMEOUT)
        )
        self.last_usage = None

    async def generate(self, prompt: str, model: Optional[str] = None) -> str:
        """Send a single user prompt and return the assistant's text response."""
        return (await self.generate_with_usage(prompt, model=model)).text

    async def generate_with_usage(
        self,
        prompt: str,
        model: Optional[str] = None,
        *,
        messages: Optional[list[dict[str, str]]] = None,
        max_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
    ) -> LLMResult:
        """Like generate(), but also return token usage (estimated if the API omits it).

        Output tokens include reasoning tokens. Used for level-assistant cost accounting.
        ``messages`` (chat roles) replaces the single user ``prompt`` when given, and
        ``max_tokens`` caps this call below the client default. Reasoning settings are sent only to Magnus models: an explicit
        ``reasoning_effort`` (low, medium or xhigh) wins; otherwise the client's
        CELERIS_THINKING / CELERIS_REASONING_EFFORT settings apply (game turns).
        Other models (celeris-1, used by moderation) never get reasoning fields.
        """
        self.last_usage = None
        model = model or self.default_model
        chat = messages if messages else [{"role": "user", "content": prompt}]
        if messages:
            prompt = "\n\n".join(str(m.get("content", "")) for m in messages)

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        body = self._body(model, chat, max_tokens, reasoning_effort)

        url = f"{self.api_url.rstrip('/')}/chat/completions"

        _inc("llm_generate_calls_total", 1)
        _evt("llm_generate", model=model, prompt_len=len(prompt), timeout_s=self.timeout)

        async def _do_post() -> LLMResult:
            response = await self._client.post(url, json=body, headers=headers)
            response.raise_for_status()
            data = response.json()
            text, reasoning = _extract_text(data)
            usage = usage_from_openai_response(data, model, prompt, text, reasoning)
            return LLMResult(text=text, usage=usage)

        last_err: Exception | None = None
        self.last_attempts = 0
        for attempt in range(1, max(1, self.max_retries) + 1):
            self.last_attempts = attempt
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

    def _body(
        self,
        model: str,
        chat: list[dict[str, str]],
        max_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
    ) -> dict[str, Any]:
        cap = self.max_tokens
        if _is_magnus(model):
            cap = min(cap, _MAGNUS_MAX_TOKENS)
        body: dict[str, Any] = {
            "model": model,
            "messages": chat,
            "max_tokens": min(max_tokens, cap) if max_tokens else cap,
        }
        if _is_magnus(model):
            if reasoning_effort:
                body["reasoning_effort"] = reasoning_effort
            elif self.thinking:
                body["reasoning_effort"] = self.reasoning_effort
            else:
                body["chat_template_kwargs"] = {"enable_thinking": False}
        return body

    async def generate_stream(
        self,
        prompt: str,
        model: Optional[str] = None,
        *,
        on_text: Optional[TextCallback] = None,
        should_stop: Optional[Any] = None,
        on_stop: Optional[Any] = None,
        max_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
    ) -> LLMResult:
        """Streamed generate_with_usage for game turns (see core.llm.streaming).

        Optional ``max_tokens`` and ``reasoning_effort`` match generate_with_usage.
        SSE streaming keeps long xhigh compile/fix calls from hitting the proxy
        read timeout that non-streaming requests can reach.
        """
        model = model or self.default_model
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        url = f"{self.api_url.rstrip('/')}/chat/completions"
        _inc("llm_generate_calls_total", 1)
        _evt("llm_generate", model=model, prompt_len=len(prompt), timeout_s=self.timeout, stream=True)
        self.last_usage = None
        result = await stream_chat_completion(
            self._client,
            url,
            headers,
            self._body(
                model,
                [{"role": "user", "content": prompt}],
                max_tokens,
                reasoning_effort,
            ),
            model=model, prompt=prompt, on_text=on_text, should_stop=should_stop, on_stop=on_stop,
            max_retries=self.max_retries, retry_base=self.retry_base,
        )
        self.last_usage = result.usage
        return result

    async def close(self):
        await self._client.aclose()
