"""
TurnOrchestrator - Coordinates one turn: prompt → (mocked) LLM → parse → apply state.

Real LLM calls (when client provided) are logged per-session to llm_logs/
under the python root. These logs never leak to thin clients or players. A player's own
calls are also kept in debug_calls and returned with that player's turn (see player_debug).
"""

from typing import Dict, Any, Callable, List, Optional
import asyncio
import copy
import inspect
import json
import random
import re
import time
from contextlib import contextmanager
from datetime import datetime, timezone

import httpx

from .session import GameSession
from ..domain.players import level_body_key, player_body_keys
from ..levels.layout import resets_on_visit
from .player_debug import debug_call, player_debug_enabled
from ..parser import ResponseParser
from ..prompt_as_code import build_arrival_prompt as build_arrival_prompt_pac
from ..prompt_as_code import enabled as prompt_as_code_enabled
from ..prompts.prompt_builder import ARRIVAL_RETRY_NOTE, ROUTER_INSTRUCTION, build_arrival_prompt
from ..llm import BaseLLMClient, create_llm_client, llm_provider, provider_of_client
from ..llm.mercury_client import SafetyGuardrailError
from ..llm.cerebras_client import prompt_cache_key_scope, output_cap_retry_scope
from ..llm.scene_config import runtime_scene_llm, runtime_scene_tick_arrival
from ..llm.streaming import RETRY_AFTER_CAP_SECONDS, parse_retry_after_seconds
from ..logging import log_llm_interaction

SAFETY_PLAYER_VIEW = (
    "Sorry. That message was stopped by a safety guardrail. "
    "Please rephrase it and try again."
)

PARSE_FAILED_PLAYER_VIEW = (
    "The narrator's reply could not be read. Please try that command again."
)

# Godot's narrative panel is a RichTextLabel with a whitelist of [b]/[i]/[u]/[color]
# only, so [hr] would show as literal text. U+2500 is in the UI font's Symbols 2 fallback.
LEVEL_INTRO_RULE = "─" * 28

# Arrival retries after a failed call wait at least this long, plus jitter.
ARRIVAL_RETRY_BACKOFF_SECONDS = 0.8
ARRIVAL_RETRY_JITTER_SECONDS = 0.2


async def _arrival_retry_sleep(exc: BaseException) -> None:
    """Wait before the second arrival attempt after the first call raised."""
    delay = ARRIVAL_RETRY_BACKOFF_SECONDS
    if (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.response is not None
        and exc.response.status_code == 429
    ):
        retry_after = parse_retry_after_seconds(exc.response.headers)
        if retry_after is not None:
            delay = max(delay, retry_after)
    delay = min(max(0.0, delay), RETRY_AFTER_CAP_SECONDS)
    await asyncio.sleep(delay + random.uniform(0.0, ARRIVAL_RETRY_JITTER_SECONDS))


def join_arrival_view(departing_view: str, arrival_view: str) -> str:
    """The departing tick's Player View, then the arrival's under a horizontal rule.

    Used only on mid-run level transitions, never on game start.
    """
    arrival = (arrival_view or "").strip()
    view = (departing_view or "").rstrip()
    if not arrival:
        return view
    if not view:
        return arrival
    return f"{view}\n\n{LEVEL_INTRO_RULE}\n\n{arrival}"


def unplaced_objects(objects: Dict[str, Any], grid: List[List[str]], keys: List[str]) -> List[str]:
    """Carried objects marked in_grid that appear in no Grid cell."""
    on_grid = set()
    for row in grid or []:
        for cell in row or []:
            if isinstance(cell, str):
                on_grid.update(p.strip() for p in cell.split(";"))
    return [k for k in keys
            if isinstance(objects.get(k), dict) and objects[k].get("in_grid") and k not in on_grid]


def full_grid_problem(grid: Any, objects: Dict[str, Any], rows: int, cols: int) -> str:
    """Why a Full Grid from an arrival turn can't replace the room's grid, or "" when it can."""
    if not isinstance(grid, list) or not grid:
        return "there was no usable ### Full Grid section"
    if len(grid) != rows or any(not isinstance(r, list) or len(r) != cols for r in grid):
        return f"the Full Grid must have exactly {rows} rows of {cols} cells"
    if any(not isinstance(c, str) for r in grid for c in r):
        return "every Full Grid cell must be a string of object names"
    names = [p.strip() for r in grid for c in r for p in c.split(";") if p.strip()]
    unknown = sorted({n for n in names if n not in objects})
    if unknown:
        return f"the Full Grid names unknown objects: {', '.join(unknown[:5])}"
    for body in player_body_keys(objects):
        if names.count(body) != 1:
            return f"{body} must appear exactly once on the Full Grid, it appears {names.count(body)} times"
    return ""


_log_failure_warned = False


async def generate_text(client: Any, prompt: str, on_text: Optional[Callable[[str], Any]] = None,
                        should_stop: Optional[Callable[[str], bool]] = None) -> str:
    """client.generate, streamed when the client can stream and someone wants the stream."""
    return (await generate_result(client, prompt, on_text=on_text, should_stop=should_stop))[0]


def _remember_usage(client: Any, usage: Any) -> None:
    """Keep the latest provider usage on the client so disk logs can read last_usage."""
    try:
        client.last_usage = usage
    except Exception:
        pass


async def generate_result(client: Any, prompt: str, on_text: Optional[Callable[[str], Any]] = None,
                          should_stop: Optional[Callable[[str], bool]] = None,
                          on_stop: Optional[Callable[[str], Any]] = None) -> tuple:
    """(text, stopped). Streams via generate_stream when available and asked for."""
    if (on_text is not None or should_stop is not None or on_stop is not None) and hasattr(
        client, "generate_stream"
    ):
        kwargs: dict[str, Any] = {"on_text": on_text, "should_stop": should_stop}
        if on_stop is not None:
            kwargs["on_stop"] = on_stop
        r = await client.generate_stream(prompt, **kwargs)
        _remember_usage(client, getattr(r, "usage", None))
        return r.text, bool(getattr(r, "stopped", False))
    text = await client.generate(prompt)
    if on_text is not None and text:
        out = on_text(text)  # no streaming: the whole reply at once
        if inspect.isawaitable(out):
            await out
    return text, False


class _NarrationRelay:
    """Turns a growing reply into Player View updates for on_narration (only when it changes)."""

    def __init__(self, on_narration: Optional[Callable[[str], Any]], json_reply: bool = False):
        self.on_narration = on_narration
        self.json_reply = json_reply
        self.last = ""
        self.first_at: Optional[float] = None

    async def feed(self, text_so_far: str) -> None:
        if self.on_narration is None:
            return
        view = ResponseParser.streaming_player_view(text_so_far, json_reply=self.json_reply)
        if not view or view == self.last:
            return
        self.last = view
        if self.first_at is None:
            self.first_at = time.perf_counter()
        out = self.on_narration(view)
        if inspect.isawaitable(out):
            await out

    def first_ms(self, t0: float) -> Optional[float]:
        return None if self.first_at is None else round((self.first_at - t0) * 1000, 1)

class TurnOrchestrator:
    """Handles the full game loop for a session (start + turns + transitions)."""

    def _one_tool_3(self) -> bool:
        """True when the current room has the OneTool3 flag."""
        template = self.session.current_level_template() or {}
        return isinstance(template, dict) and template.get("OneTool3") is True


    def __init__(self, session: GameSession, llm_client: Optional[BaseLLMClient] = None, session_id: Optional[str] = None):
        self.session = session
        self.parser = ResponseParser()
        self.llm_client = llm_client
        # Model for the arrival call after a room transition (falls back to llm_client).
        self.arrival_client: Optional[Any] = None
        # Per-scene override clients, keyed so HTTP pools are reused across turns.
        self._scene_llm_cache: Dict[tuple, Any] = {}
        self._scene_arrival_cache: Dict[tuple, Any] = {}
        self._scene_llm_bound = False
        self._pre_scene_llm_client: Optional[Any] = llm_client
        self.session_id: str = session_id or f"orchestrator-{id(self)}"
        self._last_response_text: str = ""
        self._last_prompt_sent: str = ""
        # Internal counter used only for naming LLM interaction log files.
        # (The public turn number exposed to thin clients is managed by the API layer.)
        self._llm_turn: int = 0
        self._logged_turn_for_apply: Optional[int] = None
        # This session's own model calls since the last response (see api.player_debug).
        self.debug_calls: List[Dict[str, Any]] = []
        self._program_sha: str = ""
        # Post-turn snapshots for human `snapshot` command.
        # _last_completed_turn_snapshot = most recent turn that finished
        # _penultimate_turn_snapshot   = the turn before that.
        # Human `snapshot` (after doing an action) wants the penultimate one:
        # "I just tried X, now save the state from the turn before I tried X".
        self._last_completed_turn_snapshot: Optional[Dict[str, Any]] = None
        self._penultimate_turn_snapshot: Optional[Dict[str, Any]] = None

    def _bind_scene_llm(self) -> None:
        """Point llm_client at this scene's LLM override, or restore the session default."""
        cfg = runtime_scene_llm(self.session.current_level_template())
        if cfg is None:
            if self._scene_llm_bound:
                self.llm_client = self._pre_scene_llm_client
                self._scene_llm_bound = False
            return
        client = self._scene_llm_client(cfg)
        if client is None:
            if self._scene_llm_bound:
                self.llm_client = self._pre_scene_llm_client
                self._scene_llm_bound = False
            return
        if not self._scene_llm_bound:
            self._pre_scene_llm_client = self.llm_client
        self.llm_client = client
        self._scene_llm_bound = True

    def _scene_llm_client(self, cfg) -> Optional[Any]:
        fallback = self._pre_scene_llm_client if self._scene_llm_bound else self.llm_client
        provider = cfg.provider or provider_of_client(fallback) or llm_provider()
        key = (provider, cfg.model or "", cfg.reasoning_effort or "", cfg.max_completion_tokens)
        cached = self._scene_llm_cache.get(key)
        if cached is not None:
            return cached
        try:
            client = create_llm_client(
                provider=provider,
                model=cfg.model,
                reasoning_effort=cfg.reasoning_effort,
                max_completion_tokens=cfg.max_completion_tokens,
            )
        except Exception:
            return None
        self._scene_llm_cache[key] = client
        return client

    def _arrival_client_for_scene(self) -> Optional[Any]:
        """Scene TickArrival override, else the session/env arrival client, else llm_client."""
        cfg = runtime_scene_tick_arrival(self.session.current_level_template())
        if cfg is not None:
            key = (
                cfg.provider or "",
                cfg.model or "",
                cfg.reasoning_effort or "",
                cfg.thinking,
                cfg.max_completion_tokens,
            )
            cached = self._scene_arrival_cache.get(key)
            if cached is not None:
                return cached
            try:
                from .tick_chain import create_arrival_client

                client = create_arrival_client(cfg.as_overrides() or None)
            except Exception:
                client = None
            if client is not None:
                self._scene_arrival_cache[key] = client
                return client
        return self.arrival_client or self.llm_client

    async def close_llm_clients(self) -> None:
        """Close the session default client and every cached per-scene client."""
        seen: set[int] = set()
        clients = [
            self.llm_client,
            self._pre_scene_llm_client,
            *self._scene_llm_cache.values(),
            *self._scene_arrival_cache.values(),
        ]
        for client in clients:
            if client is None or id(client) in seen:
                continue
            seen.add(id(client))
            close = getattr(client, "close", None)
            if close is None:
                continue
            try:
                result = close()
                if inspect.isawaitable(result):
                    await result
            except Exception:
                pass
        self._scene_llm_cache.clear()
        self._scene_arrival_cache.clear()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def start_run(self, use_mock: bool = False, starting_level: Optional[str] = None) -> Dict[str, Any]:
        """Start a brand new game run."""
        initial_prompt = self.session.start_run(starting_level=starting_level)
        self._last_prompt_sent = initial_prompt
        self._remember_program()
        self._bind_scene_llm()

        if not use_mock and self.llm_client is not None and not prompt_as_code_enabled():
            return await self._start_with_arrival()

        started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        t0 = time.perf_counter()
        if use_mock or self.llm_client is None:
            response_text = self._get_mock_initial_response()
            latency_ms = (time.perf_counter() - t0) * 1000
        else:
            try:
                with prompt_cache_key_scope(self._prompt_cache_key()):
                    response_text = await self.llm_client.generate(initial_prompt)
                latency_ms = (time.perf_counter() - t0) * 1000
                self._log_llm_interaction(
                    initial_prompt, response_text, command="(start)", kind="start",
                    started_at=started_at, latency_ms=round(latency_ms, 2),
                    usage=getattr(self.llm_client, "last_usage", None),
                    provider=getattr(self.llm_client, "provider", None),
                )
                self._llm_turn += 1
            except Exception as e:
                latency_ms = (time.perf_counter() - t0) * 1000
                self._log_llm_interaction(
                    initial_prompt, None, command="(start)", error=str(e), kind="start",
                    started_at=started_at, latency_ms=round(latency_ms, 2),
                )
                raise
            if self.parser.parse_response_sections(response_text, json_reply=self._one_tool_3()).get("parse_failed"):
                try:
                    retry_started = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                    retry_t0 = time.perf_counter()
                    with prompt_cache_key_scope(self._prompt_cache_key()):
                        response_text = await self.llm_client.generate(initial_prompt)
                    retry_ms = (time.perf_counter() - retry_t0) * 1000
                    latency_ms = (time.perf_counter() - t0) * 1000
                    self._log_llm_interaction(
                        initial_prompt, response_text, command="(start)", kind="start",
                        started_at=retry_started, latency_ms=round(retry_ms, 2),
                        usage=getattr(self.llm_client, "last_usage", None),
                        provider=getattr(self.llm_client, "provider", None),
                    )
                    self._llm_turn += 1
                except Exception as e:
                    latency_ms = (time.perf_counter() - t0) * 1000
                    self._log_llm_interaction(
                        initial_prompt, None, command="(start)", error=str(e), kind="start",
                        started_at=started_at, latency_ms=round(latency_ms, 2),
                    )
                    raise

        self._last_response_text = response_text

        sections = self.parser.parse_response_sections(response_text, json_reply=self._one_tool_3())
        processed = self.parser.process_response_data(
            self.session._build_level_data_for_prompt(), sections
        )
        if sections.get("parse_failed"):
            initial_msg = self.session.get_and_clear_initial_message()
            result = {
                "player_view": PARSE_FAILED_PLAYER_VIEW + ("\n\n" + initial_msg if initial_msg else ""),
                "level_name": self.session.current_level_name,
                "prompt_sent": initial_prompt,
                "simulator_response": response_text,
                "has_ended": False,
                "game_llm_latency_ms": round(latency_ms, 2),
                "parse_failed": True,
            }
            self._capture_completed_turn_snapshot(command="(start)")
            return result

        # Apply initial state
        self.session.current_objects = processed.get("current_objects", self.session.current_objects)
        self.session.current_grid = processed.get("current_grid", self.session.current_grid)
        self.session.current_states = processed.get("current_states", self.session.current_states)

        initial_msg = self.session.get_and_clear_initial_message()

        result = {
            "player_view": processed.get("player_view", "") + ("\n\n" + initial_msg if initial_msg else ""),
            "level_name": self.session.current_level_name,
            "prompt_sent": initial_prompt,
            "simulator_response": response_text,
            "has_ended": False,
            "game_llm_latency_ms": round(latency_ms, 2),
        }

        # Capture the initial state as the "previous turn" for human snapshot
        self._capture_completed_turn_snapshot(command="(start)")

        return result

    async def _start_with_arrival(self) -> Dict[str, Any]:
        """A real-model run start: the arrival call of a first visit with nothing carried, so the
        room's Arrival rule applies and its Player View describes the arrival. The room's opening
        text is shown only when that call fails (the room then stays as loaded)."""
        initial_msg = self.session.get_and_clear_initial_message()
        arrival = await self._arrive({}, False, "", use_mock=False)
        self._llm_turn += 1
        self._last_response_text = arrival.get("response", "")
        view = arrival.pop("player_view", "") or ""
        if not view.strip():
            view = initial_msg
        result = {
            "player_view": view,
            "level_name": self.session.current_level_name,
            "prompt_sent": self._last_prompt_sent,
            "simulator_response": self._last_response_text,
            "has_ended": False,
            "game_llm_latency_ms": arrival.get("latency_ms", 0),
        }
        for flag in ("has_ended", "has_won", "has_lost"):
            if arrival.pop(flag, False):
                result[flag] = True
        result["arrival"] = arrival
        self._capture_completed_turn_snapshot(command="(start)")
        return result

    async def process_command(
        self,
        player_input: str,
        use_mock: bool = False,
        chain: bool = False,
        tick_router: Optional[Any] = None,
        on_narration: Optional[Callable[[str], Any]] = None,
        log_kind: str = "tick",
    ) -> Dict[str, Any]:
        """Process one player command and handle potential level transitions.

        chain=True plays one tick of a chained command (see engine.tick_chain): the reply
        resolves only the first atomic action and the result carries "next_actions".
        With a tick_router, the router model answers simple ticks and escalates the rest.
        on_narration(text_so_far) gets the Player View while the reply streams in.
        """
        self.session.backup_for_recompute(player_input)
        call = await self.compute_turn(player_input, use_mock=use_mock, chain=chain,
                                       tick_router=tick_router, on_narration=on_narration,
                                       log_kind=log_kind)
        return await self.apply_turn(player_input, call, use_mock=use_mock, on_narration=on_narration)

    def state_fingerprint(self) -> str:
        """Changes whenever anything a turn prompt is built from changes."""
        s = self.session
        return json.dumps([s.current_level_name, s.current_objects, s.current_grid, s.current_states,
                           s.current_behaviors], sort_keys=True, default=str)

    async def compute_turn(
        self,
        player_input: str,
        use_mock: bool = False,
        chain: bool = False,
        tick_router: Optional[Any] = None,
        on_narration: Optional[Callable[[str], Any]] = None,
        log_kind: str = "tick",
    ) -> Dict[str, Any]:
        """The LLM half of a turn: build the prompt and get the reply, without touching the world.

        apply_turn() applies it. Kept apart so a chain tick can be computed ahead of time
        (speculatively) and applied only if the player lets the chain go on.
        """
        prompt = self.session.build_turn_prompt(player_input, chain=chain)
        self._last_prompt_sent = prompt
        self._logged_turn_for_apply = None
        self._remember_program()
        self._bind_scene_llm()
        narration = _NarrationRelay(on_narration, json_reply=self._one_tool_3())

        t0 = time.perf_counter()
        generated = await self._generate_turn_reply(
            player_input, prompt, use_mock=use_mock, chain=chain, tick_router=tick_router,
            narration=narration, on_narration=on_narration, log_kind=log_kind, t0=t0,
        )
        if generated.get("safety"):
            return generated
        response_text = generated["response_text"]
        tick_info = generated["tick_info"]
        if self.parser.parse_response_sections(response_text, json_reply=self._one_tool_3()).get("parse_failed"):
            retry = await self._generate_turn_reply(
                player_input, prompt, use_mock=use_mock, chain=chain, tick_router=tick_router,
                narration=narration, on_narration=on_narration, log_kind=log_kind, t0=t0,
            )
            if retry.get("safety"):
                return retry
            response_text = retry["response_text"]
            tick_info = retry["tick_info"]
        return {
            "prompt": prompt,
            "chain": chain,
            "response_text": response_text,
            "latency_ms": (time.perf_counter() - t0) * 1000,
            "tick_info": tick_info,
            "first_narration_ms": narration.first_ms(t0),
        }

    async def _generate_turn_reply(
        self,
        player_input: str,
        prompt: str,
        *,
        use_mock: bool,
        chain: bool,
        tick_router: Optional[Any],
        narration: "_NarrationRelay",
        on_narration: Optional[Callable[[str], Any]],
        log_kind: str,
        t0: float,
    ) -> Dict[str, Any]:
        """One simulator call for compute_turn (mock, router, or main model)."""
        started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        tick_info: Dict[str, Any] = {}
        with prompt_cache_key_scope(self._prompt_cache_key()), self._one_tool_output_cap(command=player_input):
            return await self._generate_turn_reply_call(
                player_input, prompt, use_mock=use_mock, chain=chain, tick_router=tick_router,
                narration=narration, on_narration=on_narration, log_kind=log_kind, t0=t0,
                started_at=started_at, tick_info=tick_info,
            )

    @contextmanager
    def _one_tool_output_cap(self, *, arrival: bool = False, command: Optional[str] = None):
        name = self._prompt_cache_key()
        target = (
            name in ("00_one_tool", "11_one_tool_2", "14_one_tool_3")
            or name.startswith("one_tool_")
        )
        if not target:
            yield
            return
        level = self.session.current_level_template() or {}
        cfg = (runtime_scene_tick_arrival(level) if arrival else runtime_scene_llm(level)) if target else None
        if not target or level.get("Timeline") or (cfg is not None and cfg.max_completion_tokens is not None):
            yield
            return

        started_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        t0 = time.perf_counter()

        def log_truncated(result):
            self._log_llm_interaction(
                self._last_prompt_sent,
                result.text,
                command="(arrival)" if arrival else command,
                error="Output cut off at 7000 tokens; retrying once at 12288",
                kind="arrival" if arrival else "tick",
                started_at=started_at,
                latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                usage=result.usage,
                provider="cerebras",
            )

        with output_cap_retry_scope(log_truncated):
            yield

    def _prompt_cache_key(self) -> str:
        """Cerebras prompt_cache_key: the current level, shared by every player in that level."""
        return (self.session.current_level_name or "").strip()

    async def _generate_turn_reply_call(
        self,
        player_input: str,
        prompt: str,
        *,
        use_mock: bool,
        chain: bool,
        tick_router: Optional[Any],
        narration: "_NarrationRelay",
        on_narration: Optional[Callable[[str], Any]],
        log_kind: str,
        t0: float,
        started_at: str,
        tick_info: Dict[str, Any],
    ) -> Dict[str, Any]:
        if use_mock or (self.llm_client is None and tick_router is None):
            response_text = self._get_mock_turn_response(player_input)
            await narration.feed(response_text)
        elif chain and tick_router is not None:
            # Same prompt (same RandomData) plus the router's escape instruction.
            router_prompt = prompt + ROUTER_INSTRUCTION
            try:
                tick = await tick_router.resolve(prompt, router_prompt, on_text=narration.feed)
            except SafetyGuardrailError as e:
                self._log_llm_interaction(
                    prompt, None, command=player_input, error=str(e), kind=log_kind,
                    started_at=started_at, latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
                return {"safety": self._safety_result(prompt, t0)}
            except Exception as e:
                self._log_llm_interaction(
                    router_prompt, None, command=player_input, error=str(e), kind=log_kind,
                    started_at=started_at, latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
                raise
            escalated = tick.route == "escalated"
            tick_latency_ms = round(tick.router_ms + tick.solver_ms, 2)
            for call in tick.calls:
                label = player_input if call["role"] == "solver" else f"{player_input} [router]"
                call_ms = call.get("latency_ms")
                self._log_llm_interaction(
                    call["prompt"], call["response"], command=label,
                    model=call.get("model"), kind=log_kind,
                    started_at=call.get("started_at"),
                    latency_ms=round(call_ms, 2) if call_ms is not None else None,
                    role=call.get("role"),
                    escalated=escalated,
                    router_ms=round(tick.router_ms, 2),
                    solver_ms=round(tick.solver_ms, 2) if escalated else None,
                    tick_latency_ms=tick_latency_ms,
                    usage=call.get("usage"),
                    provider=call.get("provider"),
                    escalation_reason=call.get("escalation_reason") or None,
                    router_decision=call.get("router_decision"),
                )
            self._llm_turn += 1
            response_text = tick.text
            tick_info = {
                "tick_route": tick.route,
                "tick_model": tick.model,
                "router_ms": round(tick.router_ms, 2),
                "solver_ms": round(tick.solver_ms, 2),
                "router_cut": tick.router_cut,
                "router_reply": tick.router_reply,
                "router_usage": tick.router_usage,
                "solver_usage": tick.solver_usage,
                "router_decision": tick.route,
                "escalation_reason": tick.escalation_reason,
            }
        else:
            try:
                response_text = await generate_text(
                    self.llm_client, prompt, on_text=narration.feed if on_narration else None
                )
                latency_ms = (time.perf_counter() - t0) * 1000
                self._log_llm_interaction(
                    prompt, response_text, command=player_input, kind=log_kind,
                    started_at=started_at, latency_ms=round(latency_ms, 2),
                    usage=getattr(self.llm_client, "last_usage", None),
                    provider=getattr(self.llm_client, "provider", None),
                )
                self._llm_turn += 1
            except SafetyGuardrailError as e:
                self._log_llm_interaction(
                    prompt, None, command=player_input, error=str(e), kind=log_kind,
                    started_at=started_at, latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
                return {"safety": self._safety_result(prompt, t0)}
            except Exception as e:
                self._log_llm_interaction(
                    prompt, None, command=player_input, error=str(e), kind=log_kind,
                    started_at=started_at, latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
                raise
        return {"response_text": response_text, "tick_info": tick_info}

    async def apply_turn(self, player_input: str, call: Dict[str, Any], use_mock: bool = False,
                         on_narration: Optional[Callable[[str], Any]] = None) -> Dict[str, Any]:
        """Apply a compute_turn() reply to the world (parse, update state, level transition).

        On a level transition this also runs the arrival call in the destination room.
        """
        if call.get("safety"):
            self._disk_log_turn(player_input, call, call["safety"], parsed={}, errors=["safety_rejected"])
            return call["safety"]
        before_objects = copy.deepcopy(self.session.current_objects)
        before_grid = copy.deepcopy(self.session.current_grid)
        prompt = call["prompt"]
        note = getattr(self.session, "designer_note", "")
        if note and note in (prompt or ""):
            self.session.designer_note = ""  # the model has seen the live edit once
        self._consume_notes(prompt)
        clock = getattr(self.session, "world_clock", None)
        if clock is not None and "A new day began." in (prompt or ""):
            clock["new_day_pending"] = False
        chain = call["chain"]
        response_text = call["response_text"]
        tick_info = call["tick_info"]
        latency_ms = call["latency_ms"]

        self._last_response_text = response_text

        sections = self.parser.parse_response_sections(response_text, json_reply=self._one_tool_3())
        parsed = {
            "player_view": sections.get("player_view") or "",
            "object_updates": sections.get("object_updates") or {},
            "grid_delta": sections.get("grid_delta") or {},
            "ending_status": sections.get("ending_status") or {},
            "next_actions": sections.get("next_actions") or "",
            "parse_failed": bool(sections.get("parse_failed")),
        }
        if parsed["parse_failed"]:
            # compute_turn already retried once. Do not apply an empty no-op tick.
            result = {
                "player_view": PARSE_FAILED_PLAYER_VIEW,
                "has_ended": False,
                "has_won": False,
                "has_lost": False,
                "new_level": "",
                "prompt_sent": prompt,
                "simulator_response": response_text,
                "game_llm_latency_ms": round(latency_ms, 2),
                "parse_failed": True,
            }
            if call.get("first_narration_ms") is not None:
                result["first_narration_ms"] = call["first_narration_ms"]
            if chain:
                result["next_actions"] = ""
                result.update(tick_info)
            self._disk_log_turn(
                player_input, call, result, parsed=parsed, errors=["parse_failed"],
                before_objects=before_objects, before_grid=before_grid,
            )
            return result
        processed = self.parser.process_response_data(
            self.session._build_level_data_for_prompt(), sections
        )

        result = {
            "player_view": processed["player_view"],
            "has_ended": processed["has_ended"],
            "has_won": processed.get("has_won", False),
            "has_lost": processed.get("has_lost", False),
            "new_level": processed["new_level"],
            "transitions": processed.get("transitions") or [],
            "ended_players": processed.get("ended_players") or [],
            "prompt_sent": prompt,
            "simulator_response": response_text,
            "game_llm_latency_ms": round(latency_ms, 2),
        }
        if call.get("first_narration_ms") is not None:
            result["first_narration_ms"] = call["first_narration_ms"]
        if chain:
            result["next_actions"] = sections.get("next_actions", "") or ""
            result.update(tick_info)
            # None: the tick set no window (the caller uses the cap). A number is milliseconds.
            result["reaction_window_ms"] = sections.get("reaction_window_ms")

        transitions = list(processed.get("transitions") or [])
        if (processed["new_level"] or transitions) and not (
            processed.get("has_ended") and (processed.get("has_won") or processed.get("has_lost"))
        ):
            # Transition path:
            # - Inside _handle: apply this turn's deltas to the *leaving* room (so player ends up at the exit in the saved state),
            #   save the leaving room, then switch to target (rely on load_level for first-visit entry or saved state for returns),
            #   apply carried persist data.
            # - We still do not use the processed post-state as the live world for the *target* room.
            # Shared persistent rooms keep this loop on the leaving room; the API moves each leaving player.
            if getattr(self.session, "hold_shared_transition", False):
                self.session.current_objects = processed.get("current_objects", self.session.current_objects)
                self.session.current_grid = processed.get("current_grid", self.session.current_grid)
                self.session.current_states = processed.get("current_states", self.session.current_states)
                self.session.save_current_room_state()
                pending: List[Dict[str, Any]] = []
                source = transitions or ([{
                    "target_level": processed["new_level"],
                    "persistency_keys": processed.get("persistency_keys", []),
                    "message_to_new_level": processed.get("message_to_new_level", ""),
                }] if processed["new_level"] else [])
                for item in source:
                    persist_keys = list(item.get("persistency_keys") or [])
                    data, behaviors = self.session.extract_persistent_payload(persist_keys)
                    pending.append({
                        "target_level": item.get("target_level") or "",
                        "persistency_keys": persist_keys,
                        "message_to_new_level": item.get("message_to_new_level") or "",
                        "persistent_player_data": data,
                        "persistent_player_behaviors": behaviors,
                    })
                self.session.pending_shared_transitions = pending
            else:
                previous_level_id = self.session.current_level_name or None
                revisit = self._handle_level_transition(processed)
                dest = self.session.normalize_level_stem(processed["new_level"])
                if self.session.current_level_name == dest:
                    arrival = await self._arrive(processed, revisit, result["player_view"],
                                                 use_mock=use_mock, on_narration=on_narration,
                                                 previous_level_id=previous_level_id)
                    result["player_view"] = arrival.pop("player_view")
                    for flag in ("has_ended", "has_won", "has_lost"):
                        if arrival.pop(flag, False):
                            result[flag] = True
                    result["arrival"] = arrival
        else:
            # Normal turn: apply the simulator's object/grid/state updates
            self.session.current_objects = processed["current_objects"]
            self.session.current_grid = processed["current_grid"]
            self.session.current_states = processed["current_states"]

        # Capture a clean snapshot of this completed turn (post-state) for human "previous turn" snapshots
        self._capture_completed_turn_snapshot(command=player_input)
        errors = ["parse_failed"] if parsed["parse_failed"] else []
        state_after_sha = self._disk_log_turn(
            player_input, call, result, parsed=parsed, errors=errors,
            before_objects=before_objects, before_grid=before_grid,
        )
        try:
            from ..logging.trajectory import is_telemetry_enabled
            if is_telemetry_enabled():
                from ..logging.llm_interactions import store_state_snapshot
                state_before_sha = store_state_snapshot(self.session_id or "", before_grid, before_objects)
                if not state_after_sha:
                    state_after_sha = store_state_snapshot(
                        self.session_id or "",
                        self.session.current_grid or [],
                        self.session.current_objects or {},
                    )
                result["_telemetry"] = {
                    "reasoning": sections.get("raw_reasoning") or "",
                    "object_updates": parsed["object_updates"],
                    "grid_delta": parsed["grid_delta"],
                    "state_before_sha": state_before_sha,
                    "state_after_sha": state_after_sha,
                }
        except Exception:
            pass
        return result

    def _safety_result(self, prompt: str, t0: float) -> Dict[str, Any]:
        return {
            "player_view": SAFETY_PLAYER_VIEW,
            "safety_rejected": True,
            "has_ended": False,
            "has_won": False,
            "has_lost": False,
            "new_level": "",
            "prompt_sent": prompt,
            "simulator_response": "",
            "game_llm_latency_ms": round((time.perf_counter() - t0) * 1000, 2),
        }

    async def recompute_last_turn(self) -> Dict[str, Any]:
        """Restore previous state and re-run the last command (for debugging bad LLM output)."""
        if not self.session.restore_from_backup():
            return {"error": "No backup available for recompute"}

        if not self.session.last_player_input:
            return {"error": "No previous input to recompute"}

        return await self.process_command(self.session.last_player_input, log_kind="recompute")

    # ------------------------------------------------------------------
    # Turn Repro Snapshots support
    # ------------------------------------------------------------------

    def capture_last_turn_snapshot(
        self, player_view: str = "", extra: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Build a rich repro snapshot for the *last completed turn*, using the
        recompute backup (the pre-command Markov state + the command that was
        issued for it) + the I/O that resulted.

        This provides the pre-turn state + post-turn I/O bundle, which is useful
        for recompute-style debugging (exact reproduction of a specific LLM call).
        Human `snapshot` and agent tester snapshots now use capture_previous_turn_snapshot
        instead (post-state of the penultimate turn, for "save the world as I last saw it").

        Returns None if no backup from a previous turn is available.
        """
        import copy
        import time

        backup = self.session.get_recompute_backup()
        if not backup:
            return None

        cmd = self.session.last_player_input or ""
        extra = dict(extra or {})
        # Note: player_view param is accepted for compatibility but is no longer
        # stored as a top-level duplicate field (it is part of simulator_response).

        # Pre-turn Markov state from the backup (the whole point of this method).
        # Backup now includes behaviors (captured at the pre-turn moment).
        pre_state = {
            "objects": backup["objects"],
            "grid": backup["grid"],
            "behaviors": backup.get("behaviors", copy.deepcopy(self.session.current_behaviors)),
            "states": backup["states"],
        }

        # Assemble directly (previous-turn semantics + post-turn I/O from live orchestrator).
        # This replaces the old "build live then mutate" hack with an explicit construction.
        snapshot = {
            "version": 1,
            "turn": -1,  # callers override with the real completed turn number
            "timestamp": time.time(),
            "level_name": self.session.current_level_name,
            "command": cmd,
            "state": pre_state,
            "grid": copy.deepcopy(backup["grid"]),
            # No top-level player_view (avoid duplication with simulator_response)
            "simulator_prompt": getattr(self, "_last_prompt_sent", ""),
            "simulator_response": getattr(self, "_last_response_text", ""),
            "player_state": copy.deepcopy(self.session.current_states.get(level_body_key(self.session.current_objects) or "PlayerBody", "")),
            "goal_index": getattr(self.session, "current_goal_index", None),
            "metadata": {
                "captured_by": extra.get("captured_by", "unknown"),
            },
        }

        if extra:
            snapshot["metadata"].update({k: v for k, v in extra.items() if k != "captured_by"})
            if "reasoning_context" in extra:
                snapshot["reasoning_context"] = extra["reasoning_context"]

        return snapshot

    def _capture_completed_turn_snapshot(self, command: str) -> None:
        """Internal: store clean post-turn snapshots of completed turns.

        We keep two levels so that `snapshot` in human play can go back to
        the turn *before* the most recent action the player took.
        """
        try:
            from core.headless import repro_snapshot
            new_snap = repro_snapshot.build_snapshot_dict(
                turn=-1,
                command=command,
                session=self.session,
                orchestrator=self,
            )
        except Exception:
            new_snap = None

        # Shift: the previous "last" becomes the penultimate
        self._penultimate_turn_snapshot = self._last_completed_turn_snapshot
        self._last_completed_turn_snapshot = new_snap

    def capture_previous_turn_snapshot(
        self, player_view: str = "", extra: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """
        Return a clean snapshot of "the previous turn" for human play.

        For the human `snapshot` command this means: the turn *before* the most
        recent action the player just took.

        Example the user wants:
            look around  (Turn 2 result)
            drink        (Turn 3 result)
            snapshot     --> should give a clean snapshot of Turn 2 ("look around")

        This uses the penultimate completed-turn data (post-state + matching view
        from when that turn actually finished).

        Returns None if we don't have a turn before the most recent one yet.
        """
        if not self._penultimate_turn_snapshot:
            return None

        import copy

        snap = copy.deepcopy(self._penultimate_turn_snapshot)

        # Do not override player_view here. The snapshot was built at turn completion time
        # with the correct view for that turn (now only present inside simulator_response
        # to avoid duplicate fields in the snapshot format).

        if extra:
            snap.setdefault("metadata", {})
            snap["metadata"].update({k: v for k, v in extra.items() if k != "captured_by"})
            if "captured_by" in extra:
                snap["metadata"]["captured_by"] = extra["captured_by"]
            if "reasoning_context" in extra:
                snap["reasoning_context"] = extra["reasoning_context"]

        return snap

    def restore_from_snapshot(self, snapshot: Dict[str, Any]) -> None:
        """
        Restore a GameSession to the Markov state recorded in a snapshot.
        Also restores the last prompt/response fields for debug visibility.

        This is a convenience wrapper around the single canonical
        GameSession.restore_markov_state (strict, single path).
        """
        state = snapshot.get("state", {})
        self.session.restore_markov_state(state)

        if "level_name" in snapshot:
            self.session.current_level_name = snapshot["level_name"]

        # Restore last I/O so "last" / debug commands see the snapshot's history
        self._last_prompt_sent = snapshot.get("simulator_prompt", "")
        self._last_response_text = snapshot.get("simulator_response", "")

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _handle_level_transition(self, processed: Dict[str, Any]) -> bool:
        """On NewLevel: apply the LLM-provided leaving deltas to the *current* room as they
        are, then save it for return visits. Then extract persist, load/restore the *target*
        room and apply carried data. The arrival call (_arrive) places the player after this.
        Returns True when the target room was restored from an earlier visit.
        """
        new_level = processed["new_level"]
        persist_keys = processed.get("persistency_keys", [])

        leaving_level = self.session.current_level_name
        if leaving_level:
            # Apply deltas from this transition turn that position the player at the exit
            # *in the leaving room*. This makes the saved snapshot have the player at
            # the door used (for correct re-entry position on future return).
            # We only do this for the leaving room; target gets its own placement.
            self.session.current_objects = processed.get("current_objects", self.session.current_objects)
            self.session.current_grid = processed.get("current_grid", self.session.current_grid)
            self.session.current_states = processed.get("current_states", self.session.current_states)

            self.session.save_current_room_state()

        # Extract carry-over (player object etc.) from the (now exit-positioned) leaving state.
        self.session.extract_persistent_data(persist_keys)

        # Restore saved state if previously visited this room; else fresh template.
        fresh = resets_on_visit(self.session._resolve_level_template(new_level))
        restored = False if fresh else self.session._restore_room_state(new_level)
        if not restored:
            if not self.session.load_level(new_level):
                print(f"Orchestrator: FAILED level transition to {new_level}")
                return False

        # Merge latest carried attributes (health, inv, etc.) onto the (restored or fresh) target.
        self.session.apply_persistent_data()

        # Position: the arrival call (_arrive) places the player in the restored or fresh room.

        print(f"Orchestrator: Level transition complete -> {self.session.current_level_name}")

        # Stash carried message (used only on fresh start_run for now; "not yet" for mid-run)
        carried_msg = processed.get("message_to_new_level", "")
        if carried_msg:
            self.session._initial_message_cache[self.session.current_level_name] = carried_msg
        return restored

    async def _arrive(self, processed: Dict[str, Any], revisit: bool, departing_view: str,
                      use_mock: bool = False,
                      on_narration: Optional[Callable[[str], Any]] = None,
                      previous_level_id: Optional[str] = None,
                      shared_room: bool = False,
                      event: bool = False) -> Dict[str, Any]:
        """The arrival call: the destination room (saved or template, carried data merged in),
        the MessageToNewLevel and PersistencyKeys, and the room's opening text go to the model,
        which answers as a normal turn (placing the player, applying arrival rules, adapting the
        opening text into the Player View). Re-asked once if the reply can't be read or leaves a
        carried in_grid object off the Grid; after that the room stays as loaded (player possibly
        unplaced, the next command fixes it) and the failure is reported for the debug log.

        shared_room asks the model for a Grid Delta so other occupants already in the room stay
        put. The model's delta is applied as-is; placement, doorway collisions, and occupant
        positions are resolved by the model.
        """
        from .tick_chain import _model_of

        s = self.session
        level = s.current_level_name
        intro = s.get_level_initial_message(level)
        keys = [k for k in (processed.get("persistency_keys") or []) if isinstance(k, str)]
        full_grid = (not use_mock and not prompt_as_code_enabled() and not shared_room)
        level_data = s._build_level_data_for_prompt()
        carried = processed.get("message_to_new_level", "")
        if getattr(s, "world_clock", None) is not None:
            s._timed_reset_check()
        world_clock = getattr(s, "world_clock", None)
        empty_since = world_clock.get("empty_since") if world_clock is not None else None
        if prompt_as_code_enabled() and not event:
            base_prompt = build_arrival_prompt_pac(level_data, carried, keys, intro, revisit)
        elif world_clock is not None:
            base_prompt = build_arrival_prompt(
                level_data, carried, keys, intro, revisit, previous_level_id=previous_level_id,
                shared_room=shared_room, event=event, world_clock=world_clock,
            )
        else:
            base_prompt = build_arrival_prompt(
                level_data, carried, keys, intro, revisit, previous_level_id=previous_level_id,
                shared_room=shared_room, event=event,
            )
        if getattr(s, "multiplayer_section", ""):
            base_prompt += "\n\n" + s.multiplayer_section + "\n"
        for note in getattr(s, "prompt_notes", None) or []:
            base_prompt += "\n\n" + note + "\n"  # pending notes (catch-up, join, leave...) as on a tick
        self._last_prompt_sent = base_prompt
        self._bind_scene_llm()
        client = self._arrival_client_for_scene()
        model = "mock" if use_mock else (_model_of(client) if client is not None else None)
        relay = _NarrationRelay(
            (lambda view: on_narration(join_arrival_view(departing_view, view))) if on_narration else None,
            json_reply=self._one_tool_3(),
        )

        prompt, text, problem, attempts = base_prompt, "", "", 0
        last_exc: Optional[BaseException] = None
        t0 = time.perf_counter()
        for attempt in (1, 2):
            attempts = attempt
            if attempt == 2:
                if last_exc is not None:
                    await _arrival_retry_sleep(last_exc)
                prompt = base_prompt + ARRIVAL_RETRY_NOTE.format(problem=problem)
            if use_mock:
                text = self._get_mock_arrival_response(intro, keys=keys, shared_room=shared_room)
            elif client is None:
                problem = "no model is configured for the arrival call"
                break
            else:
                call_started = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
                call_t0 = time.perf_counter()
                try:
                    with prompt_cache_key_scope(self._prompt_cache_key()), self._one_tool_output_cap(arrival=True):
                        text = await generate_text(client, prompt, on_text=relay.feed if on_narration else None)
                    self._consume_notes(prompt)  # the model has seen them once
                    call_ms = round((time.perf_counter() - call_t0) * 1000, 2)
                    self._log_llm_interaction(
                        prompt, text, command="(arrival)", model=model, kind="arrival",
                        started_at=call_started, latency_ms=call_ms,
                        usage=getattr(client, "last_usage", None),
                        provider=getattr(client, "provider", None),
                    )
                except Exception as e:  # safety stop, network error, ...
                    call_ms = round((time.perf_counter() - call_t0) * 1000, 2)
                    self._log_llm_interaction(
                        prompt, None, command="(arrival)", error=str(e), model=model,
                        kind="arrival", started_at=call_started, latency_ms=call_ms,
                    )
                    text, problem = "", f"the call failed ({e})"
                    last_exc = e
                    continue
                last_exc = None
            if not self._one_tool_3() and not re.search(r"###\s*Player View", text or "", re.IGNORECASE):
                problem = "it could not be read (no ### Player View section)"
                continue
            sections = self.parser.parse_response_sections(text, json_reply=self._one_tool_3())
            if sections.get("parse_failed") or not (sections.get("player_view") or "").strip():
                problem = "it could not be read (no ### Player View section)"
                continue
            level_data = copy.deepcopy(s._build_level_data_for_prompt())
            arrived = self.parser.process_response_data(level_data, sections)
            if full_grid:
                old = s.current_grid or []
                problem = full_grid_problem(sections.get("full_grid"), arrived["current_objects"],
                                            len(old), len(old[0]) if old else 0)
                if problem:
                    continue
                arrived["current_grid"] = [[c.strip() for c in row] for row in sections["full_grid"]]
            missing = unplaced_objects(arrived["current_objects"], arrived["current_grid"], keys)
            if missing:
                problem = f"it left {', '.join(missing)} off the Grid"
                continue
            s.current_objects = arrived["current_objects"]
            s.current_grid = arrived["current_grid"]
            s.current_states = arrived["current_states"]
            if world_clock is not None and world_clock.get("empty_since") == empty_since:
                world_clock["empty_since"] = None
            if world_clock is not None:
                world_clock["new_day_pending"] = False
            return {
                "player_view": join_arrival_view(departing_view, arrived["player_view"]),
                "has_ended": bool(arrived.get("has_ended")),
                "has_won": bool(arrived.get("has_won")),
                "has_lost": bool(arrived.get("has_lost")),
                "level": level, "model": model, "ok": True, "attempts": attempts, "error": "",
                "response": text, "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
                # None when the arrival left ### Reaction Window empty; the caller keeps the departing tick.
                "reaction_window_ms": sections.get("reaction_window_ms"),
                "transitions": list(arrived.get("transitions") or []),
                "continue": bool(arrived.get("continue")),
            }

        print(f"Orchestrator: arrival in {level} failed after {attempts} attempt(s): {problem}")
        return {
            # The room stays as loaded; nothing is added after the departing text.
            "player_view": join_arrival_view(departing_view, ""),
            "level": level, "model": model, "ok": False, "attempts": attempts,
            "error": problem, "response": text or "",
            "latency_ms": round((time.perf_counter() - t0) * 1000, 2),
            "transitions": [],
            "continue": False,
        }

    def _consume_notes(self, prompt: str) -> None:
        """One-shot notes: those the model has just seen in this prompt are dropped."""
        notes = getattr(self.session, "prompt_notes", None)
        if notes:
            self.session.prompt_notes = [n for n in notes if n not in (prompt or "")]

    def _get_mock_arrival_response(
        self, intro: str, keys: Optional[List[str]] = None, shared_room: bool = False,
    ) -> str:
        """Mock arrival: the opening text as the Player View, no state changes.

        Shared-room mocks place carried in_grid objects with a Grid Delta, matching the
        real arrival contract now that the engine no longer pre-places the arriver.
        """
        delta = "{}"
        if shared_room:
            delta = self._mock_shared_arrival_delta(keys or [])
        return (
            "<response>\n### Player View\n" + (intro or "") + "\n\n### Optional Object Updates\n{}\n\n"
            f"### Grid Delta\n{delta}\n\n### Ending Status\n"
            '{"HasEnded": false, "HasWon": false, "HasLost": false, "NewLevel": "", '
            '"PersistencyKeys": [], "MessageToNewLevel": ""}\n</response>'
        )

    def _mock_shared_arrival_delta(self, keys: List[str]) -> str:
        """Grid Delta that places each carried in_grid key that is still off the grid."""
        from ..api.persistent_world import body_on_grid, cell_names
        from ..domain.players import player_body_keys

        s = self.session
        objects = s.current_objects or {}
        pending = [
            key for key in keys
            if isinstance(objects.get(key), dict) and objects[key].get("in_grid")
            and not body_on_grid(s.current_grid, key)
        ]
        if not pending:
            return "{}"
        occupied_bodies = set(player_body_keys(objects, on_grid_only=True))
        changes: Dict[str, str] = {}
        claimed: set = set()
        for key in pending:
            placed = False
            for y, row in enumerate(s.current_grid or []):
                if not isinstance(row, list):
                    continue
                for x, cell in enumerate(row):
                    if (y, x) in claimed:
                        continue
                    names = cell_names(changes.get(f"{y},{x}", cell))
                    if not names or any(n in occupied_bodies for n in names):
                        continue
                    if key not in names:
                        names.append(key)
                    changes[f"{y},{x}"] = ";".join(names)
                    claimed.add((y, x))
                    occupied_bodies.add(key)
                    placed = True
                    break
                if placed:
                    break
        return json.dumps(changes, ensure_ascii=False)

    # ------------------------------------------------------------------
    # LLM interaction logging (per-session, never leaks to clients/players)
    # ------------------------------------------------------------------

    def _remember_program(self) -> None:
        try:
            self._program_sha = self.session.program_identity()[0]
        except Exception:
            self._program_sha = ""

    def _disk_log_turn(
        self,
        player_input: str,
        call: Dict[str, Any],
        result: Dict[str, Any],
        *,
        parsed: Dict[str, Any],
        errors: List[str],
        before_objects: Optional[Dict[str, Any]] = None,
        before_grid: Optional[List[Any]] = None,
    ) -> None:
        """Append the parsed result next to the existing llm_logs turn files."""
        try:
            from ..logging.llm_interactions import log_turn_outcome

            after_objects = self.session.current_objects or {}
            after_grid = self.session.current_grid or []
            changed = sorted(
                name for name in set(before_objects or {}) | set(after_objects)
                if (before_objects or {}).get(name) != after_objects.get(name)
            )
            from ..logging.llm_interactions import store_state_snapshot

            state_sha = store_state_snapshot(self.session_id or "", after_grid, after_objects)
            turn = self._logged_turn_for_apply if self._logged_turn_for_apply is not None else self._llm_turn
            tick_info = call.get("tick_info") or {}
            log_turn_outcome(
                self.session_id or "",
                turn=turn,
                command=player_input,
                level=self.session.current_level_name or "",
                parsed=parsed,
                state_diff={"objects": changed, "grid_changed": before_grid != after_grid},
                errors=errors,
                latency_ms=result.get("game_llm_latency_ms"),
                program_sha256=self._program_sha,
                router_decision=tick_info.get("router_decision") or tick_info.get("tick_route") or "",
                escalation_reason=tick_info.get("escalation_reason") or "",
                state_sha256=state_sha,
            )
            return state_sha
        except Exception:
            return None

    def _log_llm_interaction(
        self,
        prompt: str,
        response: Optional[str],
        *,
        command: Optional[str] = None,
        error: Optional[str] = None,
        model: Optional[str] = None,
        kind: Optional[str] = None,
        started_at: Optional[str] = None,
        latency_ms: Optional[float] = None,
        role: Optional[str] = None,
        escalated: Optional[bool] = None,
        router_ms: Optional[float] = None,
        solver_ms: Optional[float] = None,
        tick_latency_ms: Optional[float] = None,
        usage: Any = None,
        provider: Optional[str] = None,
        escalation_reason: Optional[str] = None,
        router_decision: Optional[str] = None,
    ) -> None:
        """Best-effort log of one round-trip to the game simulator LLM."""
        try:
            if model is None:
                model = getattr(self.llm_client, "default_model", None) if self.llm_client else None
            if player_debug_enabled():
                self.debug_calls.append(debug_call(
                    kind=kind, command=command, role=role, model=model, prompt=prompt,
                    response=response, error=error, latency_ms=latency_ms,
                    escalated=escalated, usage=usage,
                ))
            log_llm_interaction(
                self.session_id,
                turn=self._llm_turn,
                prompt=prompt,
                response=response,
                command=command,
                error=error,
                model=model,
                kind=kind,
                started_at=started_at,
                latency_ms=latency_ms,
                role=role,
                escalated=escalated,
                router_ms=router_ms,
                solver_ms=solver_ms,
                tick_latency_ms=tick_latency_ms,
                usage=usage,
                provider=provider,
                program_sha256=self._program_sha,
                escalation_reason=escalation_reason,
                router_decision=router_decision,
            )
            self._logged_turn_for_apply = self._llm_turn
        except Exception as e:
            # Logging must never affect gameplay, but for diagnosis we surface
            # the first failure (otherwise it is too easy for the directory
            # to stay empty with zero feedback even when real LLM calls succeed).
            global _log_failure_warned
            if not _log_failure_warned:
                print(f"[Orchestrator] WARNING: LLM interaction logging failed for session {self.session_id}: {e}")
                _log_failure_warned = True

    # ------------------------------------------------------------------
    # Mocked LLM Responses (Phase 2 only)
    # ------------------------------------------------------------------

    def _get_mock_initial_response(self) -> str:
        """Mocked response for the very first level load."""
        return """
<response>
### Player View
You arrive in a mysterious fountain room.

### Optional Object Updates
{
  "PlayerBody": {
    "z_index": 500,
    "in_grid": true,
    "state": "Healthy warrior (20 health)",
    "sprite_description": "armored adventurer with flowing red cape"
  }
}

### Grid Delta
{}

### Ending Status
{
  "HasEnded": false,
  "NewLevel": ""
}
</response>
"""

    def _mock_persistency_keys(self) -> List[str]:
        """Build PersistencyKeys for mocked transitions (mirrors prompt contract)."""
        body = "PlayerBody"
        inventory = "Inventory"
        if getattr(self.session, "persistent_shared_room", False):
            bodies = player_body_keys(self.session.current_objects or {}, on_grid_only=False)
            if bodies:
                body = bodies[0]
                named_inv = f"{body}_Inventory"
                objects = self.session.current_objects or {}
                if named_inv in objects:
                    inventory = named_inv
                elif body == "Player_1" and "Inventory" in objects:
                    inventory = "Inventory"
                else:
                    inventory = named_inv
        keys = [body, inventory]
        inv_state = self.session.current_states.get(inventory, "")
        if not inv_state:
            inv_obj = self.session.current_objects.get(inventory, {})
            inv_state = inv_obj.get("state", "")
        try:
            items = json.loads(inv_state) if isinstance(inv_state, str) else (inv_state or [])
        except json.JSONDecodeError:
            items = []

        for item in items:
            if not isinstance(item, str):
                continue
            for behavior_key, rule_text in self.session.current_behaviors.items():
                if behavior_key in keys:
                    continue
                if item in rule_text and "Inventory" in rule_text:
                    keys.append(behavior_key)
                    break
        return keys

    def _get_mock_turn_response(self, player_input: str) -> str:
        """Returns plausible mocked responses for testing transitions."""
        cmd = player_input.lower()

        if "mock die" in cmd or cmd.strip() == "die":
            return """
<response>
### Player View
You collapse, dead.

### Optional Object Updates
{
  "PlayerBody": {
    "z_index": 500,
    "in_grid": true,
    "state": "Dead warrior (0 health)",
    "sprite_description": "lifeless armored body"
  }
}

### Grid Delta
{}

### Ending Status
{
  "HasEnded": true,
  "HasWon": false,
  "HasLost": true,
  "NewLevel": "",
  "PersistencyKeys": [],
  "MessageToNewLevel": ""
}
</response>
"""

        if "exit" in cmd or "south" in cmd:
            # Simulate reaching the exit and triggering transition.
            # Include leaving deltas so that when applied before save, the leaving room
            # has the player positioned at the exit used (for correct re-entry later).
            persist_keys = json.dumps(self._mock_persistency_keys())
            persistent = bool(getattr(self.session, "persistent_shared_room", False))
            if persistent:
                ending = f"""{{
  "HasEnded": false,
  "HasWon": false,
  "HasLost": false,
  "EndedPlayers": [],
  "Transitions": [{{"TargetLevel": "treasure_dungeon_level_2", "PersistencyKeys": {persist_keys}, "MessageToNewLevel": "You escaped the fountain room. The player is still healthy. Player key is PlayerBody."}}]
}}"""
            else:
                ending = f"""{{
  "HasEnded": false,
  "NewLevel": "treasure_dungeon_level_2",
  "PersistencyKeys": {persist_keys},
  "MessageToNewLevel": "You escaped the fountain room. The player is still healthy. Player key is PlayerBody."
}}"""
            return f"""
<response>
### Player View
You step through the dark exit. The world shifts.

### Optional Object Updates
{{
  "PlayerBody": {{
    "z_index": 500,
    "in_grid": true,
    "state": "Healthy warrior (19 health)",
    "sprite_description": "armored adventurer with flowing red cape"
  }}
}}

### Grid Delta
{{
  "5,4": "Floor",
  "6,4": "Floor;PlayerBody"
}}

### Ending Status
{ending}
</response>
"""

        if "move" in cmd or "north" in cmd or "west" in cmd:
            return """
<response>
### Player View
You move carefully through the room.

### Optional Object Updates
{
  "PlayerBody": {
    "z_index": 500,
    "in_grid": true,
    "state": "Healthy warrior (20 health)",
    "sprite_description": "armored adventurer with flowing red cape"
  }
}

### Grid Delta
{
  "4,3": "Floor;PlayerBody"
}

### Ending Status
{
  "HasEnded": false,
  "NewLevel": ""
}
</response>
"""

        return """
<response>
### Player View
You wait and observe your surroundings.

### Optional Object Updates
{}

### Grid Delta
{}

### Ending Status
{
  "HasEnded": false
}
</response>
"""
