"""Celeris streaming JSON completer for offline compile / fix calls."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any, Protocol

from core.llm.celeris_client import CelerisClient, api_url_for_model
from core.llm.usage import LLMUsage

from .log import usage_fields
from .validate import DagCompilerError, extract_json_object

MAGNUS_MAX_TOKENS = 16384
DEFAULT_TIMEOUT = 300.0
DEFAULT_MODEL = "celeris-1-magnus"
DEFAULT_EFFORT = "xhigh"


@dataclass
class Completion:
    data: dict[str, Any]
    text: str
    usage: LLMUsage | None
    latency_ms: float
    metrics: dict[str, Any]


class JsonCompleter(Protocol):
    async def complete(self, prompt: str, *, label: str) -> Completion: ...

    async def close(self) -> None: ...


def make_celeris_client(
    *,
    model: str = DEFAULT_MODEL,
    effort: str = DEFAULT_EFFORT,
    timeout: float = DEFAULT_TIMEOUT,
    max_tokens: int = MAGNUS_MAX_TOKENS,
) -> CelerisClient:
    """Build a Celeris client for long xhigh compile/fix calls.

    Streaming is required: non-streaming Magnus calls can hit the ~120s proxy
    read timeout. max_tokens is capped at 16384 because higher values return 400.
    timeout defaults to 300s so xhigh reasoning can finish.
    """
    os.environ.setdefault("CELERIS_MAX_RETRIES", "5")
    client = CelerisClient(
        api_url=api_url_for_model(model),
        default_model=model,
        timeout=timeout,
    )
    client.max_tokens = min(int(max_tokens), MAGNUS_MAX_TOKENS)
    client.thinking = True
    client.reasoning_effort = effort
    return client


class CelerisJsonCompleter:
    def __init__(
        self,
        *,
        model: str = DEFAULT_MODEL,
        effort: str = DEFAULT_EFFORT,
        timeout: float = DEFAULT_TIMEOUT,
        max_tokens: int = MAGNUS_MAX_TOKENS,
        client: CelerisClient | None = None,
    ) -> None:
        self.model = model
        self.effort = effort
        self.timeout = timeout
        self.max_tokens = min(int(max_tokens), MAGNUS_MAX_TOKENS)
        self._client = client or make_celeris_client(
            model=model, effort=effort, timeout=timeout, max_tokens=self.max_tokens
        )
        self._owns_client = client is None

    async def complete(self, prompt: str, *, label: str) -> Completion:
        t0 = time.perf_counter()
        result = await self._client.generate_stream(
            prompt,
            max_tokens=self.max_tokens,
            reasoning_effort=self.effort,
        )
        latency_ms = (time.perf_counter() - t0) * 1000.0
        text = str(getattr(result, "text", "") or "")
        usage = getattr(result, "usage", None)
        usage_obj = usage if isinstance(usage, LLMUsage) else None
        try:
            data = extract_json_object(text)
        except DagCompilerError as exc:
            raise DagCompilerError(f"{label} returned unparseable JSON: {exc}") from exc
        metrics = {
            "label": label,
            "model": self.model,
            "thinking": True,
            "reasoning_effort": self.effort,
            "latency_ms": round(latency_ms, 1),
            **usage_fields(usage_obj),
        }
        return Completion(
            data=data,
            text=text,
            usage=usage_obj,
            latency_ms=latency_ms,
            metrics=metrics,
        )

    async def close(self) -> None:
        if self._owns_client:
            await self._client.close()
