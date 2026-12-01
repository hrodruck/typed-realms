"""
Tick-chain mode (experimental, off unless TICK_CHAIN=on).

A player command is played as a chain of ticks. Each tick is one LLM call that resolves
only the command's first atomic action plus the room's reaction, and hands back the rest
as free text (### Next Actions). The caller replays that text as the next tick's command,
up to TICK_CHAIN_MAX ticks, with a short reaction window between ticks for the player.

Routing per tick: the router model (Haiku) gets the normal turn prompt plus one instruction.
A simple tick comes back as a full <response> and is used as is; a complex one comes back
as just "True" (any reply without <response> escalates) and is re-asked to the solver
(Muse Ember). The engine makes no routing decisions of its own.

Multiplayer later: one tick = one call per room, with every actor's next action in it
(in random order); singleplayer only for now.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from ..llm.base import BaseLLMClient

DEFAULT_ROUTER_MODEL = "anthropic/claude-haiku-5.5"
DEFAULT_ROUTER_EFFORT = "none"
# Bedrock is left out: no structured outputs there.
DEFAULT_ROUTER_PROVIDERS = "azure,anthropic,google-vertex"
DEFAULT_SOLVER_MODEL = "meta/muse-ember"
DEFAULT_SOLVER_EFFORT = "minimal"
DEFAULT_MAX_TICKS = 5
DEFAULT_REACTION_MS = 2500

ROUTE_SIMPLE = "simple"
ROUTE_ESCALATED = "escalated"


def _env_on(name: str) -> bool:
    return os.getenv(name, "").strip().lower() in {"1", "on", "true", "yes"}


def tick_chain_enabled() -> bool:
    return _env_on("TICK_CHAIN")


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        value = int(os.getenv(name, "").strip() or default)
    except ValueError:
        value = default
    return max(low, min(high, value))


def max_ticks() -> int:
    return _env_int("TICK_CHAIN_MAX", DEFAULT_MAX_TICKS, 1, 20)


def reaction_window_ms() -> int:
    return _env_int("TICK_REACTION_MS", DEFAULT_REACTION_MS, 0, 15000)


def router_escalates(reply: str) -> bool:
    """Any router reply without a <response> block means: hand this tick to the solver."""
    return "<response>" not in (reply or "")


@dataclass
class TickResult:
    text: str  # the simulator reply that gets applied
    route: str  # simple | escalated
    model: str
    router_ms: float
    solver_ms: float = 0.0
    router_reply: str = ""
    router_usage: Any = None
    solver_usage: Any = None
    calls: list[dict[str, Any]] = field(default_factory=list)  # for llm_logs


def _model_of(client: Any) -> str:
    inner = getattr(client, "inner", client)
    return str(getattr(inner, "default_model", "") or getattr(client, "default_model", "") or "")


class TickRouter:
    """Router + solver pair for one tick."""

    def __init__(self, router: BaseLLMClient, solver: BaseLLMClient):
        self.router = router
        self.solver = solver

    @property
    def router_model(self) -> str:
        return _model_of(self.router)

    @property
    def solver_model(self) -> str:
        return _model_of(self.solver)

    async def resolve(self, prompt: str, router_prompt: str) -> TickResult:
        t0 = time.perf_counter()
        reply = await self.router.generate(router_prompt)
        router_ms = (time.perf_counter() - t0) * 1000
        router_usage = getattr(self.router, "last_usage", None)
        calls = [{"role": "router", "prompt": router_prompt, "response": reply, "model": self.router_model}]
        if not router_escalates(reply):
            return TickResult(reply, ROUTE_SIMPLE, self.router_model, router_ms,
                              router_reply=reply, router_usage=router_usage, calls=calls)
        t1 = time.perf_counter()
        text = await self.solver.generate(prompt)
        solver_ms = (time.perf_counter() - t1) * 1000
        calls.append({"role": "solver", "prompt": prompt, "response": text, "model": self.solver_model})
        return TickResult(text, ROUTE_ESCALATED, self.solver_model, router_ms, solver_ms,
                          router_reply=reply, router_usage=router_usage,
                          solver_usage=getattr(self.solver, "last_usage", None), calls=calls)

    async def close(self) -> None:
        for client in (self.router, self.solver):
            try:
                await client.close()
            except Exception:
                pass


def _providers(raw: str) -> list[str]:
    return [p.strip() for p in raw.split(",") if p.strip()]


def create_tick_router() -> TickRouter:
    """Build the OpenRouter router/solver pair from env (needs OPEN_ROUTER_API_KEY).

    TICK_ROUTER_MODEL / TICK_ROUTER_REASONING_EFFORT / TICK_ROUTER_PROVIDERS (comma list,
    pinned with allow_fallbacks false; empty = OpenRouter default routing) and the same
    TICK_SOLVER_* trio. Raises ValueError when the key is missing.
    """
    from ..llm.openrouter_client import OpenRouterClient

    router_providers = _providers(os.getenv("TICK_ROUTER_PROVIDERS", DEFAULT_ROUTER_PROVIDERS))
    solver_providers = _providers(os.getenv("TICK_SOLVER_PROVIDERS", ""))
    router = OpenRouterClient(
        default_model=os.getenv("TICK_ROUTER_MODEL", "").strip() or DEFAULT_ROUTER_MODEL,
        reasoning_effort=os.getenv("TICK_ROUTER_REASONING_EFFORT", "").strip() or DEFAULT_ROUTER_EFFORT,
        provider_order=router_providers,
        allow_fallbacks=False if router_providers else None,
    )
    solver = OpenRouterClient(
        default_model=os.getenv("TICK_SOLVER_MODEL", "").strip() or DEFAULT_SOLVER_MODEL,
        reasoning_effort=os.getenv("TICK_SOLVER_REASONING_EFFORT", "").strip() or DEFAULT_SOLVER_EFFORT,
        provider_order=solver_providers,
        allow_fallbacks=False if solver_providers else None,
    )
    return TickRouter(router, solver)
