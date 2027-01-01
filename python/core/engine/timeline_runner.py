from __future__ import annotations

import asyncio
from core.engine.state_apply import apply_ending_status
import copy
import json
import math
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from core.engine.timeline import (
    CallCompletionResult,
    CallContext,
    CallProfile,
    TimelineConfig,
    TimelineEvent,
    TimelineWorld,
    is_timeline_level,
    snap_time,
)
from core.levels.dungeon import level_links, reachable_from
from core.llm.cerebras_client import CerebrasClient
from core.llm.openrouter_client import OpenRouterClient
from core.prompts.timeline_prompt import build_timeline_prompt, parse_timeline_reply
from core.prompts.timeline_primitives_prompt import (
    IncrementalEventsParser,
    build_primitives_prompt,
    parse_primitives_reply,
)

try:
    from core.logging.metrics import log_error, log_structured
except Exception:  # pragma: no cover
    log_error = None  # type: ignore
    log_structured = None  # type: ignore

IDLE_PAUSE_SEC = 120.0
MAX_RECENT_CALLS = 20


def _format_timeline_debug(
    world: TimelineWorld,
    room_id: str,
    header: str,
    raw_reply: str = "",
) -> str:
    """Pleasant, compact view of the timeline state for the Debug panel (Timeline realm only)."""
    room = world.rooms.get(room_id)
    lines = [header, ""]
    if room is not None:
        lines.append(f"── Command Queue ({room_id}, t={world.now:.1f}s) ──")
        recent_cmds = room.command_queue[-8:]
        if not recent_cmds:
            lines.append("  (empty)")
        else:
            for c in recent_cmds:
                st = "cancelled" if c.cancelled else ("done" if c.done else ("superseded" if c.superseded else "open"))
                lines.append(f"  [{c.send_time:5.1f}s] ({st}, {c.kind}, {c.id}) {c.actor}: {c.text}")
        lines.append("")
        if room.primitives is not None:
            lines.append(f"── Active Primitives ({len(room.primitives.active)}) ──")
            if not room.primitives.active:
                lines.append("  (none)")
            else:
                for act, ap in sorted(room.primitives.active.items()):
                    lines.append(f"  {act}: {ap.summary()}")
            lines.append("")
            lines.append(f"── Pending Primitive Events ({len(room.primitives.pending_events)}) ──")
            for pev in room.primitives.pending_events[:14]:
                lines.append(f"  [{pev.at:5.1f}s] {pev.actor}: {pev.primitive_kind or 'narrate'} {str(pev.narrate)[:60]}")
        else:
            lines.append(f"── Event Schedule (horizon={room.horizon_until:.1f}s, {len(room.schedule)} upcoming) ──")
            if not room.schedule:
                lines.append("  (empty)")
            else:
                for ev in room.schedule[:14]:
                    flag = "!" if ev.dangerous else " "
                    narr = str(ev.narration or "").replace("\n", " ").strip()
                    if len(narr) > 90:
                        narr = narr[:87] + "..."
                    lines.append(f"  [{ev.at:5.1f}s]{flag} {ev.kind[:4]:4s} {ev.actor}: {narr}")
    if raw_reply:
        lines.append("")
        lines.append("── Raw Model Reply ──")
        lines.append(raw_reply)
    return "\n".join(lines)


class TimelineSessionRunner:
    """Real-time 0.1 s server clock + background LLM scheduler for a Timeline realm session."""

    def __init__(
        self,
        session_id: str,
        entry: dict[str, Any],
        start_level: str,
        use_mock: bool = False,
        on_state_changed: Optional[Callable[[str], Awaitable[None]]] = None,
    ):
        self.session_id = session_id
        self.entry = entry
        self.start_level = start_level
        self.use_mock = use_mock
        self.on_state_changed = on_state_changed

        orch = entry["orchestrator"]
        repo = orch.session.level_repo
        start_raw = repo.get_level(start_level) or {}
        self.config = TimelineConfig.from_level(start_raw)
        self.world = TimelineWorld(self.config)

        # Load every room in this Timeline dungeon into the shared-clock world.
        all_raw = {n: repo.get_level(n) for n in repo.list_levels() if repo.get_level(n)}
        names = sorted(reachable_from(start_level, level_links(all_raw))) if start_level in all_raw else [start_level]
        if start_level not in names:
            names.insert(0, start_level)

        player_body_tpl = copy.deepcopy(
            (start_raw.get("Objects") or {}).get("PlayerBody")
            or {
                "z_index": 500,
                "in_grid": True,
                "state": "Healthy warrior (health 15/15); armored; ControlledBy: Player; Speed: normal pace, about 1.4 s per tile",
                "sprite_description": "armored adventurer with flowing red cape. Their armor is dark.",
            }
        )
        for name in names:
            raw = all_raw.get(name)
            if not raw or not is_timeline_level(raw):
                continue
            objs = copy.deepcopy(raw.get("Objects") or {})
            grid = copy.deepcopy(raw.get("Grid") or [])
            if name == start_level:
                objs.setdefault("PlayerBody", copy.deepcopy(player_body_tpl))
            self.world.add_room(
                room_id=name,
                objects=objs,
                grid=grid,
                behaviors=json.dumps(raw.get("Behaviors") or {}, ensure_ascii=False),
                players={"PlayerBody"} if name == start_level else set(),
                movement_library=raw.get("MovementLibrary"),
            )

        self.start_mono = time.monotonic()
        self.last_touch_mono = self.start_mono
        self.last_narrative: str = str(start_raw.get("InitialMessage") or "")
        self.last_narrative_salience: str = "normal"
        self.ambient_narrative: str = ""
        self.last_step_animations: list[dict[str, Any]] = []
        self.last_step_animations_version: int = -1
        self.queued_display_commands: list[Any] = []
        self.has_ended: bool = False
        self.has_won: bool = False
        self.has_lost: bool = False
        self.pending_debug: list[dict[str, Any]] = []
        self.recent_calls: list[dict[str, Any]] = []

        self._clients: dict[tuple[str, str, str, int], Any] = {}
        self._wake = asyncio.Event()
        self._lock = asyncio.Lock()
        self._log_turn: Optional[int] = None
        self._attempt_log: dict[str, Any] = {}
        self._stopped = False
        self._clock_task: Optional[asyncio.Task] = None
        self._sched_task: Optional[asyncio.Task] = None
        self._call_tasks: set[asyncio.Task] = set()

        self._sync_orchestrator_state()

    def current_room_id(self) -> str:
        for rid, room in self.world.rooms.items():
            if "PlayerBody" in room.players:
                return rid
        return self.start_level

    def current_room(self):
        return self.world.rooms[self.current_room_id()]

    def touch(self) -> None:
        self.last_touch_mono = time.monotonic()
        self._wake.set()

    def start(self) -> None:
        if self._clock_task is None:
            self._clock_task = asyncio.create_task(self._clock_loop())
        if self._sched_task is None:
            self._sched_task = asyncio.create_task(self._scheduler_loop())
        self._wake.set()

    async def stop(self) -> None:
        self._stopped = True
        self._wake.set()
        for task in (self._clock_task, self._sched_task, *list(self._call_tasks)):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._call_tasks.clear()
        for client in self._clients.values():
            try:
                await client.aclose()
            except Exception:
                pass
        self._clients.clear()

    def _client_for(self, profile: CallProfile) -> Any:
        key = (profile.provider, profile.model, profile.reasoning_effort, profile.max_completion_tokens)
        if key not in self._clients:
            if profile.provider == "openrouter":
                self._clients[key] = OpenRouterClient(
                    default_model=profile.model,
                    reasoning_effort=profile.reasoning_effort,
                )
            elif profile.provider == "cerebras":
                self._clients[key] = CerebrasClient(
                    default_model=profile.model,
                    reasoning_effort=profile.reasoning_effort,
                    max_completion_tokens=profile.max_completion_tokens,
                )
            else:
                raise ValueError(f"Unsupported Timeline provider: {profile.provider}")
        return self._clients[key]

    def _elapsed_s(self) -> float:
        return round(max(0.0, time.monotonic() - self.start_mono), 3)

    @contextmanager
    def _planning_time(self, at: float):
        """Use an approximate time for scheduling without moving the playback clock."""
        playback_now = self.world.now
        self.world.now = at
        try:
            yield
        finally:
            self.world.now = playback_now

    def _sync_orchestrator_state(self) -> None:
        room = self.current_room()
        sess = self.entry["orchestrator"].session
        sess.current_level_name = room.room_id
        sess.current_objects = copy.deepcopy(room.objects)
        sess.current_grid = copy.deepcopy(room.grid)

    def room_id_for_actor(self, actor: str) -> str:
        for rid, room in self.world.rooms.items():
            if actor in room.players:
                return rid
        return self.current_room_id()

    def add_joined_player(self, member: dict[str, Any], join_note: str) -> None:
        """Register a joining multiplayer member in the active Timeline room and ask the model to place them."""
        self.touch()
        rid = self.current_room_id()
        room = self.world.rooms[rid]
        body = str(member.get("body") or "PlayerBody2")
        room.players.add(body)
        now_s = snap_time(self._elapsed_s(), self.config.tick_step_s)
        self.world.enqueue_command(rid, body, join_note, send_time=now_s, kind="arrival")
        self.entry["world_version"] = int(self.entry.get("world_version", 0)) + 1
        self._wake.set()

    def enqueue_player_command(self, text: str, actor: str = "PlayerBody") -> dict[str, Any]:
        """Enqueue a player command and return immediately with an echoed intent."""
        self.touch()
        cmd_text = (text or "").strip()
        actor_key = (actor or "PlayerBody").strip() or "PlayerBody"
        room_id = self.room_id_for_actor(actor_key)
        room = self.world.rooms[room_id]
        if actor_key not in room.players:
            room.players.add(actor_key)
        now_s = snap_time(self._elapsed_s(), self.config.tick_step_s)
        if cmd_text:
            entry_cmd = self.world.enqueue_command(room_id, actor_key, cmd_text, send_time=now_s, kind="command")
            self.queued_display_commands = [
                c for c in self.queued_display_commands if not (c.actor == actor_key and c.superseded)
            ]
            self.queued_display_commands.append(entry_cmd)
            self.last_narrative = f"[i]> {cmd_text}[/i]"
            self.entry["turn"] = int(self.entry.get("turn", 1)) + 1
            self.entry["world_version"] = int(self.entry.get("world_version", 0)) + 1
            self.pending_debug.append(
                {
                    "role": "timeline · queue",
                    "kind": "queue",
                    "command": cmd_text,
                    "model": "timeline-clock",
                    "response": _format_timeline_debug(
                        self.world,
                        room_id,
                        f"Queued player command at t={now_s:.1f}s (input remains open while model schedules).",
                    ),
                    "prompt": "",
                }
            )
            self._wake.set()
        return {"room_id": room_id, "send_time": now_s}

    def pending_player_actions(self) -> str:
        """Display-only plan: the player's commands that still have upcoming events.

        Shows what the player asked for (e.g. "chase the rat"), never the narration of
        events that have not played yet.
        """
        if self.has_ended:
            return ""
        room = self.current_room()
        if self.config.is_primitives:
            lines_p: list[str] = []
            for cmd in room.open_commands(self.world.now):
                if cmd.kind == "command" and cmd.actor == "PlayerBody":
                    txt = (cmd.text or "").strip()
                    if txt and txt not in lines_p:
                        lines_p.append(txt)
            return "; ".join(lines_p)
        events = sorted(
            (ev for ev in room.schedule if ev.actor == "PlayerBody"),
            key=lambda ev: ev.at,
        )
        ids: list[str] = []
        for ev in events:
            for cid in ev.source_command_ids:
                if cid not in ids:
                    ids.append(cid)
        texts: dict[str, str] = {}
        for other in self.world.rooms.values():
            for cmd in other.command_queue:
                if cmd.kind == "command" and cmd.actor == "PlayerBody":
                    texts[cmd.id] = cmd.text
        lines: list[str] = []
        for cid in ids:
            text = (texts.get(cid) or "").strip()
            if text and text not in lines:
                lines.append(text)
        return "; ".join(lines)

    def displayed_narrative(self) -> str:
        status = self.world.closing_status
        if not status:
            return self.last_narrative
        return f"{self.last_narrative}\n\n{status}" if self.last_narrative else status

    def displayed_queued_commands(self) -> list[str]:
        if self.has_ended:
            return []
        return [cmd.text for cmd in self.queued_display_commands if not cmd.cancelled]

    def drain_debug(self) -> list[dict[str, Any]]:
        out = list(self.pending_debug)
        self.pending_debug.clear()
        return out

    def step_animations_for_version(self, world_version: int) -> list[dict[str, Any]]:
        if world_version == self.last_step_animations_version:
            return list(self.last_step_animations)
        return []

    @property
    def is_primitives_mode(self) -> bool:
        return bool(self.config.is_primitives)

    async def step_player(self, direction: Any, actor: str = "PlayerBody") -> dict[str, Any]:
        """Execute an immediate one-tile player step in primitives mode with no model call."""
        self.touch()
        if not self.config.is_primitives:
            return {"ok": False, "blocked": True, "reason": "not_primitives_mode", "cooldown_ms": 0}
        async with self._lock:
            room_id = self.room_id_for_actor(actor)
            room = self.world.rooms.get(room_id)
            if room is None or room.primitives is None:
                return {"ok": False, "blocked": True, "reason": "no_room", "cooldown_ms": 0}
            now = snap_time(self._elapsed_s(), self.config.tick_step_s)
            res = room.primitives.execute_instant_step(room, actor, direction, now)
            if actor == "PlayerBody":
                self.queued_display_commands.clear()
            if res.get("ok"):
                self._sync_orchestrator_state()
                self.entry["turn"] = int(self.entry.get("turn", 1)) + 1
                new_ver = int(self.entry.get("world_version", 0)) + 1
                self.entry["world_version"] = new_ver
                anim = res.get("animation")
                self.last_step_animations = [anim] if anim else []
                self.last_step_animations_version = new_ver
                if res.get("woke"):
                    self._wake.set()
            elif res.get("blocked") and res.get("message"):
                self.ambient_narrative = str(res["message"])
                self.entry["world_version"] = int(self.entry.get("world_version", 0)) + 1
        if (res.get("ok") or res.get("blocked")) and self.on_state_changed is not None:
            await self.on_state_changed(self.session_id)
        return res

    async def _clock_loop(self) -> None:
        step = self.config.tick_step_s
        tick = 1
        try:
            while not self._stopped and not self.has_ended:
                # Sleep until an absolute boundary so processing time does not accumulate.
                delay = self.start_mono + tick * step - time.monotonic()
                await asyncio.sleep(max(0.0, delay))
                if self._stopped or self.has_ended:
                    break
                elapsed = max(0.0, time.monotonic() - self.start_mono)
                tick = max(tick + 1, math.floor(elapsed / step + 1e-9) + 1)
                if (time.monotonic() - self.last_touch_mono) > IDLE_PAUSE_SEC:
                    continue
                async with self._lock:
                    played = self.world.advance_to(self._elapsed_s())
                    if played:
                        player_lines: list[tuple[str, str]] = []
                        tick_step_anims: list[dict[str, Any]] = []
                        for rec in played:
                            end = rec.event.ending_status or {}
                            if end.get("HasEnded") is True or end.get("HasWon") is True or end.get("HasLost") is True:
                                self.has_ended, self.has_won, self.has_lost = apply_ending_status(
                                    end, current=(self.has_ended, self.has_won, self.has_lost)
                                )
                                if self.has_ended:
                                    self.entry["run_ended"] = True
                            if rec.event.actor == "PlayerBody":
                                ids = set(rec.event.source_command_ids)
                                self.queued_display_commands = [
                                    cmd for cmd in self.queued_display_commands if cmd.id not in ids
                                ]
                            if getattr(rec.event, "step_animations", None):
                                tick_step_anims.extend(rec.event.step_animations)
                            txt = rec.narrations.get("PlayerBody")
                            if txt:
                                sal = str(getattr(rec.event, "salience", "normal") or "normal").lower()
                                if sal == "ambient":
                                    self.ambient_narrative = txt.replace("\n", " ").strip()
                                else:
                                    player_lines.append((sal, txt))
                        if player_lines:
                            self.last_narrative = "\n\n".join(t for _, t in player_lines)
                            self.last_narrative_salience = "high" if any(sl == "high" for sl, _ in player_lines) else "normal"
                        self._sync_orchestrator_state()
                        self.entry["turn"] = int(self.entry.get("turn", 1)) + 1
                        new_ver = int(self.entry.get("world_version", 0)) + 1
                        self.entry["world_version"] = new_ver
                        if tick_step_anims:
                            self.last_step_animations = tick_step_anims
                            self.last_step_animations_version = new_ver
                        self._wake.set()
                if played and self.on_state_changed is not None:
                    await self.on_state_changed(self.session_id)
        except asyncio.CancelledError:
            pass

    async def _invoke_model(self, ctx: CallContext, prompt: str) -> tuple[str, dict[str, Any], float, str | None]:
        t0 = time.monotonic()
        if self.use_mock:
            await asyncio.sleep(0.05)
            cmds = ", ".join(c.text for c in ctx.pending_commands) or "ambient tick"
            mock_json = json.dumps(
                {
                    "events": [
                        {
                            "at": ctx.reference_time,
                            "kind": "intent",
                            "actor": "PlayerBody" if ctx.pending_commands else "World",
                            "perceivers": ["all"],
                            "dangerous": False,
                            "narration": f"You act on: {cmds}.",
                        }
                    ],
                }
            )
            return f"<response>\n{mock_json}\n</response>", {"input_tokens": 100, "output_tokens": 60, "reasoning_tokens": 0}, (time.monotonic() - t0) * 1000.0, "stop"

        client = self._client_for(ctx.profile)
        res = await client.generate_with_usage(prompt)
        dt_ms = (time.monotonic() - t0) * 1000.0
        usage_dict = {
            "input_tokens": int(getattr(res.usage, "input_tokens", 0) or 0),
            "output_tokens": int(getattr(res.usage, "output_tokens", 0) or 0),
            "reasoning_tokens": int(getattr(res.usage, "reasoning_tokens", 0) or 0),
        }
        reasoning = getattr(res, "reasoning", "") or ""
        self._attempt_log = {"reasoning": reasoning, "usage": res.usage}
        return res.text or "", usage_dict, dt_ms, getattr(res, "finish_reason", None)

    def _log_attempt(self, ctx: CallContext, room_id: str, prompt: str, started_at: str,
                     attempt: int, response: Optional[str], latency_ms: float,
                     finish_reason: Optional[str], error: str) -> None:
        """Append one attempt to the shared per-session LLM log. Never raises."""
        if self.use_mock:
            return
        try:
            from core.logging.llm_interactions import get_session_log_dir, log_llm_interaction
            orch = self.entry.get("orchestrator")
            if self._log_turn is None:
                last = int(getattr(orch, "_llm_turn", 0) or 0)
                turns = get_session_log_dir(self.session_id) / "turns"
                if turns.is_dir():
                    for f in turns.iterdir():
                        head = f.name.split("_", 1)[0]
                        if head.isdigit():
                            last = max(last, int(head))
                self._log_turn = last
            self._log_turn += 1
            if orch is not None and hasattr(orch, "_llm_turn"):
                orch._llm_turn = max(int(orch._llm_turn or 0), self._log_turn)
            cmd = "; ".join(c.text for c in ctx.pending_commands) or (
                "pre-fill" if ctx.call.prefill else "refill")
            log_llm_interaction(
                self.session_id,
                turn=self._log_turn,
                prompt=prompt,
                response=response,
                command=cmd,
                error=error or None,
                model=ctx.profile.model,
                kind=f"timeline_{ctx.call.call_type}",
                started_at=started_at,
                latency_ms=latency_ms,
                role=f"timeline · {ctx.call.call_type} · {room_id} · attempt {attempt + 1}"
                     + (f" · finish_reason={finish_reason}" if finish_reason else ""),
                usage=self._attempt_log.get("usage"),
                provider=ctx.profile.provider,
                reasoning=self._attempt_log.get("reasoning", ""),
            )
        except Exception as exc:
            print(f"[Timeline] WARNING: LLM interaction logging failed for session {self.session_id}: {exc!r}")

    async def _invoke_primitives_model(
        self,
        ctx: CallContext,
        prompt: str,
        on_event: Optional[Callable[[Any], Awaitable[None]]] = None,
    ) -> tuple[str, dict[str, Any], float, str | None, int]:
        t0 = time.monotonic()
        if self.use_mock:
            await asyncio.sleep(0.05)
            cmds = ", ".join(c.text for c in ctx.pending_commands) or "idle"
            ev_list = []
            for act in (ctx.required_actors or ["PlayerBody"]):
                ev_list.append({
                    "at": ctx.cutoff,
                    "actor": act,
                    "continue": True,
                    "narrate": f"{act} responds to: {cmds}." if act == "PlayerBody" else "",
                    "salience": "high" if act == "PlayerBody" else "ambient",
                })
            mock_json = json.dumps({"done_commands": [], "events": ev_list})
            return f"<response>\n{mock_json}\n</response>", {"input_tokens": 100, "output_tokens": 60, "reasoning_tokens": 0}, (time.monotonic() - t0) * 1000.0, "stop", 0

        client = self._client_for(ctx.profile)
        lib_keys = list((ctx.movement_library or {}).keys())
        parser = IncrementalEventsParser(ctx.cutoff, library_keys=lib_keys)

        async def _on_text(text_so_far: str) -> None:
            if on_event is None:
                return
            for ev in parser.feed(text_so_far):
                await on_event(ev)

        if hasattr(client, "generate_stream"):
            res = await client.generate_stream(prompt, on_text=_on_text)
        else:
            res = await client.generate_with_usage(prompt)
        dt_ms = (time.monotonic() - t0) * 1000.0
        usage_dict = {
            "input_tokens": int(getattr(res.usage, "input_tokens", 0) or 0),
            "output_tokens": int(getattr(res.usage, "output_tokens", 0) or 0),
            "reasoning_tokens": int(getattr(res.usage, "reasoning_tokens", 0) or 0),
        }
        reasoning = getattr(res, "reasoning", "") or ""
        self._attempt_log = {"reasoning": reasoning, "usage": res.usage}
        return res.text or "", usage_dict, dt_ms, getattr(res, "finish_reason", None), parser.emitted_count

    async def _run_primitives_call(self, room_id: str, ctx: CallContext) -> None:
        raw_text = ""
        usage: dict[str, Any] = {}
        dt_ms = 0.0
        finish_reason: str | None = None
        events: list[Any] = []
        done_commands: list[str] = []
        error_msg = ""
        retry_note = ""
        streamed_count = 0
        replaced_actors: set[str] = set()
        prompt = ""

        for attempt in range(2):
            prompt = build_primitives_prompt(ctx, retry_note=retry_note)
            raw_text = ""
            usage = {}
            finish_reason = None
            done_commands = []
            self._attempt_log = {}
            attempt_started = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            attempt_t0 = time.monotonic()

            async def _on_streamed(ev: Any) -> None:
                async with self._lock:
                    with self._planning_time(snap_time(self._elapsed_s(), self.config.tick_step_s)):
                        self.world.apply_streamed_primitive_event(ctx.call, ev, replaced_actors)

            try:
                on_ev = _on_streamed if attempt == 0 else None
                raw_text, usage, dt_ms, finish_reason, n_streamed = await self._invoke_primitives_model(
                    ctx, prompt, on_event=on_ev
                )
                streamed_count = n_streamed if attempt == 0 else 0
                events, done_commands, parse_err = parse_primitives_reply(
                    raw_text, ctx.cutoff, library_keys=(ctx.movement_library or {}).keys()
                )
                written = {ev.actor for ev in events}
                missing = [a for a in (ctx.required_actors or []) if a not in written]
                empty_bad = (not events and not done_commands and bool(ctx.required_actors))
                truncated_empty = (finish_reason == "length" and not events) or (not raw_text.strip())
                if parse_err is None and not truncated_empty and not empty_bad and not missing:
                    error_msg = ""
                    self._log_attempt(ctx, room_id, prompt, attempt_started, attempt, raw_text, dt_ms, finish_reason, "")
                    break
                if parse_err:
                    error_msg = parse_err
                    retry_note = "Your previous reply was not valid JSON inside <response>...</response>. Output valid JSON only."
                elif missing:
                    error_msg = f"missing_required_actors:{','.join(missing)}"
                    retry_note = (
                        f"Missing events for required actor(s): {', '.join(missing)}. "
                        "Include an event or " + json.dumps({"at": round(ctx.cutoff, 1), "actor": "...", "continue": True}) + " for each."
                    )
                else:
                    error_msg = f"empty_or_truncated(finish_reason={finish_reason})"
                    retry_note = "An empty reply is not valid. Address every actor in Required Actors."
            except Exception as exc:
                error_msg = f"model_error: {exc!r}"
                events, done_commands = [], []
                retry_note = "Previous call failed; respond with valid primitives JSON."

            self._log_attempt(ctx, room_id, prompt, attempt_started, attempt, raw_text,
                              (time.monotonic() - attempt_t0) * 1000.0, finish_reason, error_msg)

        ret_s = snap_time(self._elapsed_s(), self.config.tick_step_s)
        async with self._lock:
            room = self.world.rooms[room_id]
            if room.primitives is not None and dt_ms > 0:
                room.primitives.record_latency(dt_ms / 1000.0)
            with self._planning_time(ret_s):
                comp = self.world.complete_primitives_call(
                    ctx.call,
                    events,
                    done_commands=done_commands,
                    returned_at=ret_s,
                    streamed_count=streamed_count,
                    replaced_actors=replaced_actors,
                )
            cmd_label = "; ".join(c.text for c in ctx.pending_commands) or ("pre-fill" if ctx.call.prefill else "wake")
            header = (
                f"Call: primitives ({ctx.profile.reasoning_effort})  "
                f"Room: {room_id}  Started: {ctx.call.started_at:.1f}s  Cutoff: {ctx.call.cutoff:.1f}s  "
                f"Returned: {ret_s:.1f}s ({dt_ms:.0f} ms)  Status: {comp.status}"
                + (f" (+{comp.shift_s:.1f}s shift)" if comp.shift_s else "")
                + f"  Events: {comp.events_applied}  Streamed: {streamed_count}"
                + (f"  Done: {','.join(comp.done_commands_marked)}" if comp.done_commands_marked else "")
            )
            dbg = {
                "role": "timeline · primitives",
                "kind": "primitives",
                "command": cmd_label,
                "model": f"{ctx.profile.provider}/{ctx.profile.model} ({ctx.profile.reasoning_effort})",
                "latency_ms": round(dt_ms, 1),
                "usage": usage,
                "error": error_msg,
                "response": _format_timeline_debug(self.world, room_id, header, raw_reply=raw_text),
                "prompt": prompt,
            }
            self.pending_debug.append(dbg)
            self.recent_calls.append(
                {
                    "call_type": "primitives",
                    "room_id": room_id,
                    "started_at": ctx.call.started_at,
                    "cutoff": ctx.call.cutoff,
                    "returned_at": ret_s,
                    "latency_ms": round(dt_ms, 1),
                    "status": comp.status,
                    "shift_s": comp.shift_s,
                    "events_applied": comp.events_applied,
                    "streamed_events": streamed_count,
                    "error": error_msg,
                    "commands": [c.text for c in ctx.pending_commands],
                }
            )
            if len(self.recent_calls) > MAX_RECENT_CALLS:
                self.recent_calls = self.recent_calls[-MAX_RECENT_CALLS:]
            self.entry["world_version"] = int(self.entry.get("world_version", 0)) + 1
            self._wake.set()

        if self.on_state_changed is not None:
            await self.on_state_changed(self.session_id)

    async def _run_one_call(
        self,
        room_id: str,
        call_type: str,
        target_actor: Optional[str] = None,
        ctx: Optional[CallContext] = None,
    ) -> None:
        if call_type == "primitives":
            if ctx is None:
                async with self._lock:
                    with self._planning_time(snap_time(self._elapsed_s(), self.config.tick_step_s)):
                        ctx = self.world.start_call(room_id, "primitives")
            await self._run_primitives_call(room_id, ctx)
            return
        if ctx is None:
            async with self._lock:
                with self._planning_time(snap_time(self._elapsed_s(), self.config.tick_step_s)):
                    ctx = self.world.start_call(room_id, call_type, target_actor=target_actor)  # type: ignore[arg-type]
                prompt = build_timeline_prompt(ctx, danger_lead_s=self.config.lead_s())
        else:
            prompt = build_timeline_prompt(ctx, danger_lead_s=self.config.lead_s())

        raw_text = ""
        usage: dict[str, Any] = {}
        dt_ms = 0.0
        finish_reason: str | None = None
        events: list[TimelineEvent] = []
        done_commands: list[str] = []
        horizon: float | None = None
        parse_err: str | None = None
        error_msg = ""

        # Safety bound: on an empty or truncated reply, log it and retry once.
        for attempt in range(2):
            raw_text = ""
            usage = {}
            finish_reason = None
            done_commands = []
            self._attempt_log = {}
            attempt_started = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            attempt_t0 = time.monotonic()
            try:
                raw_text, usage, dt_ms, finish_reason = await self._invoke_model(ctx, prompt)
                default_cids = ctx.call.command_ids if call_type == "player_fast" else []
                events, horizon, done_commands, parse_err = parse_timeline_reply(
                    raw_text, source_command_ids=default_cids
                )
                truncated_empty = (finish_reason == "length" and not events) or (not raw_text.strip())
                if parse_err is None and not truncated_empty:
                    error_msg = ""
                    self._log_attempt(ctx, room_id, prompt, attempt_started, attempt,
                                      raw_text, dt_ms, finish_reason, "")
                    break
                error_msg = parse_err or f"truncated_or_empty(finish_reason={finish_reason})"
            except Exception as exc:
                error_msg = f"model_error: {exc!r}"
                events, horizon = [], None

            self._log_attempt(ctx, room_id, prompt, attempt_started, attempt, raw_text,
                              (time.monotonic() - attempt_t0) * 1000.0, finish_reason, error_msg)

            if log_error is not None:
                log_error(
                    "timeline_model_retry" if attempt == 0 else "timeline_model_failed",
                    error_msg,
                    session_id=self.session_id,
                    room_id=room_id,
                    call_type=call_type,
                    attempt=attempt + 1,
                    finish_reason=finish_reason,
                )
            else:
                print(f"[Timeline] {room_id} {call_type} attempt {attempt + 1} failed: {error_msg}")

        ret_s = snap_time(self._elapsed_s(), self.config.tick_step_s)
        async with self._lock:
            with self._planning_time(ret_s):
                failed = bool(error_msg) and not events
                if failed and call_type in ("reacting", "player_fast"):
                    # A failed reaction or fast call must not replace the unplayed future with nothing.
                    room = self.world.rooms[room_id]
                    if call_type == "player_fast":
                        akey = ctx.call.target_actor or "PlayerBody"
                        if room.fast_in_flight.get(akey) is not None and room.fast_in_flight[akey].call_id == ctx.call.call_id:
                            room.fast_in_flight.pop(akey, None)
                    elif room.in_flight is not None and room.in_flight.call_id == ctx.call.call_id:
                        room.in_flight = None
                    comp = CallCompletionResult(
                        status="applied",
                        call_id=ctx.call.call_id,
                        room_id=room_id,
                        call_type=call_type,  # type: ignore[arg-type]
                        cutoff=ctx.call.cutoff,
                        returned_at=ret_s,
                        events_applied=0,
                    )
                else:
                    comp = self.world.complete_call(
                        ctx.call,
                        events,
                        horizon_until=ctx.horizon_target,
                        returned_at=ret_s,
                        done_commands=done_commands,
                    )
            # Keep earlier unplayed commands visible when a rewrite replaces their events.
            tracked_actor = ctx.call.target_actor or "PlayerBody"
            if call_type in ("reacting", "player_fast") and tracked_actor not in (ctx.call.excluded_actors or ()):
                room = self.world.rooms[room_id]
                returned = {ev.id for ev in events}
                new_player_events = [
                    ev for ev in room.schedule if ev.id in returned and ev.actor == tracked_actor
                ]
                linked = {
                    cid for other in self.world.rooms.values() for ev in other.schedule
                    if ev.actor == tracked_actor for cid in ev.source_command_ids
                }
                own = {cmd.id for cmd in ctx.pending_commands}
                room_commands = {cmd.id for cmd in room.command_queue}
                missing = [
                    cmd for cmd in self.queued_display_commands
                    if (cmd.fast_triggered if call_type == "player_fast" else cmd.react_triggered)
                    and cmd.id not in linked
                    and (cmd.id in own or cmd.id in room_commands)
                ]
                if new_player_events:
                    carried = [cmd.id for cmd in missing]
                    for ev in new_player_events:
                        ev.source_command_ids = list(ev.source_command_ids) + carried
                else:
                    # Nothing will play for these commands (for example, both attempts failed).
                    drop = {cmd.id for cmd in missing}
                    self.queued_display_commands = [
                        cmd for cmd in self.queued_display_commands if cmd.id not in drop
                    ]
            cmd_label = "; ".join(c.text for c in ctx.pending_commands) or ("(pre-fill)" if ctx.call.prefill else "(refill)")
            header = (
                f"Call: {call_type} ({ctx.profile.reasoning_effort})  "
                f"Room: {room_id}  Started: {ctx.call.started_at:.1f}s  Cutoff: {ctx.call.cutoff:.1f}s  "
                f"Returned: {ret_s:.1f}s ({dt_ms:.0f} ms)  Status: {comp.status}"
                + (f" (+{comp.shift_s:.1f}s shift)" if comp.shift_s else "")
                + f"  Events: {comp.events_applied}"
                + (f"  Done: {','.join(comp.done_commands_marked)}" if comp.done_commands_marked else "")
                + (f"  DroppedExcluded: {comp.dropped_excluded_events}" if comp.dropped_excluded_events else "")
                + (f"  DroppedRefillOverwrites: {comp.dropped_refill_overwrites}" if comp.dropped_refill_overwrites else "")
            )
            dbg = {
                "role": f"timeline · {call_type}",
                "kind": call_type,
                "command": cmd_label,
                "model": f"{ctx.profile.provider}/{ctx.profile.model} ({ctx.profile.reasoning_effort})",
                "latency_ms": round(dt_ms, 1),
                "usage": usage,
                "error": error_msg,
                "response": _format_timeline_debug(self.world, room_id, header, raw_reply=raw_text),
                "prompt": prompt,
            }
            self.pending_debug.append(dbg)
            self.recent_calls.append(
                {
                    "call_type": call_type,
                    "room_id": room_id,
                    "started_at": ctx.call.started_at,
                    "cutoff": ctx.call.cutoff,
                    "returned_at": ret_s,
                    "latency_ms": round(dt_ms, 1),
                    "status": comp.status,
                    "shift_s": comp.shift_s,
                    "events_applied": comp.events_applied,
                    "error": error_msg,
                    "commands": [c.text for c in ctx.pending_commands],
                }
            )
            if len(self.recent_calls) > MAX_RECENT_CALLS:
                self.recent_calls = self.recent_calls[-MAX_RECENT_CALLS:]
            self.entry["world_version"] = int(self.entry.get("world_version", 0)) + 1
            self._wake.set()

        if self.on_state_changed is not None:
            await self.on_state_changed(self.session_id)

    def _spawn_call(self, ctx: CallContext) -> None:
        task = asyncio.create_task(
            self._run_one_call(
                ctx.call.room_id,
                ctx.call.call_type,
                target_actor=ctx.call.target_actor,
                ctx=ctx,
            )
        )
        self._call_tasks.add(task)
        task.add_done_callback(self._call_tasks.discard)

    async def _scheduler_loop(self) -> None:
        try:
            while not self._stopped and not self.has_ended:
                if (time.monotonic() - self.last_touch_mono) > IDLE_PAUSE_SEC:
                    await asyncio.sleep(1.0)
                    continue
                to_launch: list[CallContext] = []
                async with self._lock:
                    with self._planning_time(snap_time(self._elapsed_s(), self.config.tick_step_s)):
                        for rid, actor in self.world.pick_next_fast_calls():
                            to_launch.append(self.world.start_call(rid, "player_fast", target_actor=actor))
                        picked = self.world.pick_next_call()
                        if picked is not None:
                            rid, ctype = picked
                            to_launch.append(self.world.start_call(rid, ctype))
                if to_launch:
                    for ctx in to_launch:
                        self._spawn_call(ctx)
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass
