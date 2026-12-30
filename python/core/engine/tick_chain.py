"""
Tick-chain mode (experimental, off unless TICK_CHAIN=on).

A player command is played as a chain of ticks. Each tick is one LLM call that resolves
only the command's first atomic action plus the room's reaction, and hands back the rest
as free text (### Next Actions). The caller replays that text as the next tick's command,
up to TICK_CHAIN_MAX ticks, with a short reaction window between ticks for the player.

Routing per tick: the router model (Celeris Magnus, thinking off) gets the normal turn prompt
plus a short instruction: follow this room's Routing rule, and to escalate, return only "True".
A resolved tick comes back as a full <response> and is used as is; any reply without <response>
is re-asked to the solver (Magnus, thinking on, effort low). Chain ticks keep the debug-only
reasoning sections (router and solver) unless TICK_REASONING_SECTION=off.

Multiplayer later: one tick = one call per room, with every actor's next action in it
(in random order); singleplayer only for now.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import re
import time
from datetime import datetime, timezone
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional

from ..llm.base import BaseLLMClient

# Per role (TICK_ROUTER_* / TICK_SOLVER_* / TICK_ARRIVAL_*): PROVIDER celeris | openrouter | cerebras,
# MODEL, THINKING on | off (celeris Magnus only), REASONING_EFFORT, PROVIDERS (openrouter pinning).
ROLE_DEFAULTS: dict[str, dict[str, str]] = {
    "ROUTER": {"PROVIDER": "celeris", "MODEL": "celeris-1-magnus", "THINKING": "off",
               "REASONING_EFFORT": "low", "PROVIDERS": ""},
    "SOLVER": {"PROVIDER": "celeris", "MODEL": "celeris-1-magnus", "THINKING": "on",
               "REASONING_EFFORT": "low", "PROVIDERS": ""},
    # The arrival call after every room transition (chain or not); see TurnOrchestrator._arrive.
    "ARRIVAL": {"PROVIDER": "celeris", "MODEL": "celeris-1-magnus", "THINKING": "on",
                "REASONING_EFFORT": "low", "PROVIDERS": ""},
}
DEFAULT_MAX_TICKS = 5
DEFAULT_REACTION_MS = 120_000  # 120 seconds: the only window cap, and the window when none is set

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
    """TICK_REACTION_MS, the only typing-window cap. Default and maximum are 120 seconds.

    Also the window when a tick sets none or the number cannot be parsed.
    """
    return _env_int("TICK_REACTION_MS", DEFAULT_REACTION_MS, 0, DEFAULT_REACTION_MS)


# Live clock (per realm, combat prototypes): the realm JSON can say
#   "LiveClock": true        after the player's first command the world keeps ticking: a tick
#                            that leaves nothing queued queues LIVE_CLOCK_WAIT instead, so the
#                            next tick comes after the reaction window whether the player typed
#                            or not. It stops when the run ends or after MaxTicks ticks in a row
#                            with no new player command.
#                            The model sets each next window in seconds; TICK_REACTION_MS caps every window.
#   "MaxTicks": 30           this realm's chain cap (overrides TICK_CHAIN_MAX)
#   "Recompute": true        allow Recompute in this realm; off by default (it rewinds the
#                            whole world, so it does not belong in play)
# Realms without these keys behave exactly as before. A live-clock realm plays chain ticks even
# when TICK_CHAIN is off.
LIVE_CLOCK_WAIT = "wait (no new command from the player this tick; they hold still)"
LIVE_CLOCK_MAX_TICKS = 60


def _level_int(level: Optional[dict], key: str, low: int, high: int) -> Optional[int]:
    if not isinstance(level, dict) or key not in level:
        return None
    value = level.get(key)
    if isinstance(value, bool):
        return None
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return None


DEFAULT_TICK_BUDGET_MIN_TICKS = 3


def live_clock(level: Optional[dict]) -> bool:
    """The realm keeps ticking without waiting for the player (LiveClock: true)."""
    return isinstance(level, dict) and level.get("LiveClock") is True


def tick_budget_enabled(level: Optional[dict]) -> bool:
    """Opt-in world-tick budget mode (1 world tick = 1 real second)."""
    if not isinstance(level, dict):
        return False
    cfg = level.get("TickBudget")
    if cfg is True:
        return True
    if isinstance(cfg, dict):
        return cfg.get("enabled", True) is not False
    return False


def tick_budget_min_ticks(level: Optional[dict]) -> int:
    """Minimum banked ticks before a player command triggers a call (default 3)."""
    if isinstance(level, dict) and isinstance(level.get("TickBudget"), dict):
        raw = level["TickBudget"].get("min_ticks")
        if raw is not None and not isinstance(raw, bool):
            try:
                return max(1, min(30, int(raw)))
            except (TypeError, ValueError):
                pass
    return DEFAULT_TICK_BUDGET_MIN_TICKS


def compute_tick_budget(elapsed_sec: float, min_ticks: int = DEFAULT_TICK_BUDGET_MIN_TICKS) -> int:
    """Server-authoritative tick budget (1 tick = 1s), floored at min_ticks with no upper cap."""
    floor_ticks = max(1, int(min_ticks))
    try:
        secs = int(elapsed_sec)
    except (TypeError, ValueError):
        secs = 0
    return max(floor_ticks, secs)


def next_budget_wait_ms(next_step_ticks: Optional[int], min_ticks: int = DEFAULT_TICK_BUDGET_MIN_TICKS) -> int:
    """Wait in milliseconds before auto-continuing the next queued step in tick-budget mode."""
    cap = reaction_window_ms()
    if next_step_ticks is not None and not isinstance(next_step_ticks, bool):
        try:
            ticks = int(next_step_ticks)
            if ticks > 0:
                return min(ticks * 1000, cap)
        except (TypeError, ValueError):
            pass
    return min(max(1, int(min_ticks)) * 1000, cap)


def recompute_enabled(level: Optional[dict]) -> bool:
    """The Recompute button works only in a realm that sets "Recompute": true (off by default)."""
    return isinstance(level, dict) and level.get("Recompute") is True


def realm_max_ticks(level: Optional[dict]) -> int:
    """MaxTicks from the realm, else TICK_CHAIN_MAX."""
    own = _level_int(level, "MaxTicks", 1, LIVE_CLOCK_MAX_TICKS)
    return own if own is not None else max_ticks()


def next_reaction_window_ms(chosen: Optional[int]) -> int:
    """Next tick's window in milliseconds, capped by TICK_REACTION_MS in every case.

    chosen is already milliseconds: the parser turned the model's seconds into ms, and
    kept a value of 1000 or more as milliseconds. None, or a value that is not a
    non-negative number, uses the cap itself (120 seconds unless the env sets it lower).
    """
    cap = reaction_window_ms()
    if chosen is None or isinstance(chosen, bool):
        return cap
    try:
        value = int(chosen)
    except (TypeError, ValueError):
        return cap
    if value < 0:
        return cap
    return min(value, cap)


def _unwrap_router_reply(text: str) -> str:
    """Strip wrappers and decoration so a bare True (the escalate token) can be recognized.

    Removes whitespace, <response> tags, ### section headers, empty JSON leftovers, markdown
    fences/bold/italics, wrapping quotes, and a trailing period. Repeated until stable.
    """
    s = text or ""
    for _ in range(8):
        prev = s
        s = s.strip()
        s = re.sub(r"</?response\s*>", "", s, flags=re.IGNORECASE)
        s = re.sub(r"^```(?:\w+)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
        s = re.sub(r"^#{1,6}\s*.+$", "", s, flags=re.MULTILINE)
        s = re.sub(r"\{\s*\}", "", s)
        s = re.sub(r"\[\s*\]", "", s)
        s = s.strip()
        for wrap in ("**", "__"):
            if len(s) >= 2 * len(wrap) and s.startswith(wrap) and s.endswith(wrap):
                s = s[len(wrap):-len(wrap)].strip()
        if len(s) >= 2 and s[0] == s[-1] and s[0] in "*`\"'“”‘’":
            s = s[1:-1].strip()
        if s.endswith("."):
            s = s[:-1].rstrip()
        if s == prev:
            break
    return s.strip()


def is_escalation_true(text: str) -> bool:
    """True when the reply's only remaining content is the escalate token "True"."""
    return _unwrap_router_reply(text).lower() == "true"


_ENDS_GAME = re.compile(r'"HasEnded"\s*:\s*true', re.IGNORECASE)


def escalation_reason(reply: str) -> str | None:
    """Why a router reply is handed to the solver, or None when the router keeps it.

    engine_override_game_ending ignores the room's Routing rule: a reply that
    sets HasEnded true is always solved by the stronger model.
    """
    if is_escalation_true(reply):
        return "router_returned_true"
    if "<response>" not in (reply or ""):
        return "router_reply_has_no_response"
    if _ENDS_GAME.search(reply or ""):
        return "engine_override_game_ending"
    return None


def router_escalates(reply: str) -> bool:
    """Hand this tick to the solver: a bare True (even wrapped), any reply with no <response>,
    or a reply that would end the game (win or loss), whatever the room's Routing rule says."""
    return escalation_reason(reply) is not None


def router_clearly_escalates(partial: str) -> bool:
    """Early cut while the router reply streams: the text so far is only the token True."""
    return is_escalation_true(partial)


def background_enabled() -> bool:
    """The server plays a chain on by itself when the client stops asking (TICK_BACKGROUND,
    default on); off keeps the old behavior where only the client drives the ticks."""
    return os.getenv("TICK_BACKGROUND", "").strip().lower() not in ("off", "false", "0", "no")


def speculation_enabled(level: Optional[Mapping[str, Any]] = None) -> bool:
    """Compute the next chain tick during the reaction window (TICK_SPECULATE, default off).

    A scene's TickSpeculate boolean overrides the env var. Omitted or null falls
    back to TICK_SPECULATE.
    """
    if level is not None:
        from ..llm.scene_config import runtime_scene_tick_speculate

        override = runtime_scene_tick_speculate(level)
        if override is not None:
            return override
    return os.getenv("TICK_SPECULATE", "").strip().lower() in ("on", "true", "1", "yes")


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
    router_cut: bool = False  # router stream aborted as soon as it said "True"
    calls: list[dict[str, Any]] = field(default_factory=list)  # for llm_logs
    escalation_reason: str = ""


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

    async def resolve(self, prompt: str, router_prompt: str,
                      on_text: Optional[Callable[[str], Any]] = None) -> TickResult:
        """on_text(text_so_far) follows whichever reply is used, as it streams (simple ticks:
        the router's; escalated ones: the solver's). Clients without streaming just reply."""
        from .orchestrator import generate_result

        started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        t0 = time.perf_counter()
        solver_task: Optional[asyncio.Task] = None
        solver_started_at: Optional[str] = None
        t1: Optional[float] = None
        cut_ms: Optional[float] = None

        async def _start_solver(_text: str = "") -> None:
            nonlocal solver_task, solver_started_at, t1, cut_ms
            if cut_ms is None:
                cut_ms = (time.perf_counter() - t0) * 1000
            if solver_task is not None:
                return
            solver_started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            t1 = time.perf_counter()
            solver_task = asyncio.create_task(generate_result(self.solver, prompt, on_text=on_text))

        async def _discard_solver() -> None:
            if solver_task is None:
                return
            solver_task.cancel()
            try:
                await solver_task
            except (asyncio.CancelledError, Exception):
                pass

        try:
            # The router's narration is held until its reply is complete: a reply that ends the
            # game goes to the solver, and the player should not see that ending first.
            reply, cut = await generate_result(
                self.router, router_prompt,
                should_stop=router_clearly_escalates, on_stop=_start_solver,
            )
        except Exception:
            await _discard_solver()
            raise
        router_ms = cut_ms if cut and cut_ms is not None else (time.perf_counter() - t0) * 1000
        router_usage = getattr(self.router, "last_usage", None)
        reason = escalation_reason(reply) or ""
        calls = [{"role": "router", "prompt": router_prompt, "response": reply,
                  "model": self.router_model, "started_at": started_at, "latency_ms": router_ms,
                  "usage": router_usage, "provider": getattr(self.router, "provider", None),
                  "escalation_reason": reason, "router_decision": ROUTE_ESCALATED if reason else ROUTE_SIMPLE}]
        if not reason:
            await _discard_solver()
            if on_text is not None and reply:
                out = on_text(reply)
                if inspect.isawaitable(out):
                    await out
            return TickResult(reply, ROUTE_SIMPLE, self.router_model, router_ms,
                              router_reply=reply, router_usage=router_usage, calls=calls)
        calls[0]["router_decision"] = ROUTE_ESCALATED
        try:
            if solver_task is None:
                solver_started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                t1 = time.perf_counter()
                text, _ = await generate_result(self.solver, prompt, on_text=on_text)
            else:
                text, _ = await solver_task
        except Exception:
            await _discard_solver()
            raise
        solver_ms = (time.perf_counter() - t1) * 1000
        solver_usage = getattr(self.solver, "last_usage", None)
        calls.append({"role": "solver", "prompt": prompt, "response": text,
                      "model": self.solver_model, "started_at": solver_started_at,
                      "latency_ms": solver_ms, "usage": solver_usage,
                      "provider": getattr(self.solver, "provider", None),
                      "escalation_reason": reason, "router_decision": ROUTE_ESCALATED})
        return TickResult(text, ROUTE_ESCALATED, self.solver_model, router_ms, solver_ms,
                          router_reply=reply, router_usage=router_usage,
                          solver_usage=solver_usage, calls=calls,
                          router_cut=cut, escalation_reason=reason)

    async def close(self) -> None:
        for client in (self.router, self.solver):
            try:
                await client.close()
            except Exception:
                pass


def _providers(raw: str) -> list[str]:
    return [p.strip() for p in raw.split(",") if p.strip()]


def _role_setting(role: str, key: str) -> str:
    return os.getenv(f"TICK_{role}_{key}", "").strip() or ROLE_DEFAULTS[role][key]


TICK_ROLE_PROVIDERS = frozenset({"celeris", "openrouter", "cerebras"})


def _override_str(overrides: Optional[dict[str, Any]], key: str) -> str:
    if not overrides:
        return ""
    value = overrides.get(key)
    if value is None:
        return ""
    return str(value).strip()


def _thinking_from_override(raw: Any) -> Optional[bool]:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if not text:
        return None
    return text not in ("off", "false", "0", "no")


def _build_role_client(role: str, overrides: Optional[dict[str, Any]] = None) -> BaseLLMClient:
    provider = (_override_str(overrides, "provider") or _role_setting(role, "PROVIDER")).lower()
    model = _override_str(overrides, "model") or _role_setting(role, "MODEL")
    effort = _override_str(overrides, "reasoning_effort") or _role_setting(role, "REASONING_EFFORT")
    thinking_override = _thinking_from_override(
        None if not overrides else overrides.get("thinking")
    )
    if provider == "celeris":
        from ..llm.celeris_client import CelerisClient, api_url_for_model

        client = CelerisClient(api_url=api_url_for_model(model), default_model=model)
        if thinking_override is None:
            client.thinking = _role_setting(role, "THINKING").lower() not in ("off", "false", "0", "no")
        else:
            client.thinking = thinking_override
        client.reasoning_effort = effort.lower() if effort.lower() in ("low", "medium", "xhigh") else "low"
        return client
    if provider == "openrouter":
        from ..llm.openrouter_client import OpenRouterClient

        pinned = _providers(_role_setting(role, "PROVIDERS"))
        return OpenRouterClient(default_model=model, reasoning_effort=effort,
                                provider_order=pinned, allow_fallbacks=False if pinned else None)
    if provider == "cerebras":
        from ..llm.cerebras_client import CerebrasClient

        # Role MODEL/REASONING_EFFORT defaults are Celeris-oriented; unset tick vars
        # fall through to CEREBRAS_MODEL / CEREBRAS_REASONING_EFFORT.
        tick_model = _override_str(overrides, "model") or os.getenv(f"TICK_{role}_MODEL", "").strip() or None
        tick_effort = (
            _override_str(overrides, "reasoning_effort")
            or os.getenv(f"TICK_{role}_REASONING_EFFORT", "").strip()
            or None
        )
        tick_cap = None if not overrides else overrides.get("max_completion_tokens")
        return CerebrasClient(
            default_model=tick_model,
            reasoning_effort=tick_effort,
            max_completion_tokens=tick_cap,
        )
    raise ValueError(f"Unsupported TICK_{role}_PROVIDER: {provider}")


def create_tick_router() -> TickRouter:
    """Build the router/solver pair from TICK_ROUTER_* / TICK_SOLVER_* env (defaults: Celeris
    Magnus, router thinking off, solver thinking on at effort low). Needs CELERIS_API_KEY
    (or OPEN_ROUTER_API_KEY / CEREBRAS_API_KEY for those roles); raises ValueError when it is missing."""
    return TickRouter(_build_role_client("ROUTER"), _build_role_client("SOLVER"))


def create_arrival_client(overrides: Optional[dict[str, Any]] = None) -> BaseLLMClient:
    """The arrival-call model from TICK_ARRIVAL_* env (default: Celeris Magnus, thinking on,
    effort low). Optional ``overrides`` (provider, model, reasoning_effort, thinking,
    max_completion_tokens) win over the matching env vars. Raises ValueError when its
    API key is missing."""
    return _build_role_client("ARRIVAL", overrides)
