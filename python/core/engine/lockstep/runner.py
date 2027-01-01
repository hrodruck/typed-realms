"""Async session runner bridging LockstepWorld (dormant/scheduled + alarm + wake questions) to FastAPI/WS."""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any, Awaitable, Callable, Optional

from core.api import multiplayer as mp
from core.api.models import RenderState
from core.api.render_adapter import build_render_state
from core.engine.player_debug import debug_call, player_debug_enabled
from core.levels.repository import LevelRepository
from core.prompts.lockstep_prompt import build_lockstep_prompt, build_wake_question_prompt

from .model_call import run_lockstep_model_call, run_wake_question_check
from .sim import LockstepWorld, RoomPlan, RoomSim, ScheduledEvent


class LockstepSessionRunner:
    """Runs the real-time world clock, alarms, wake-question checks, and scheduled lockstep calls."""

    def __init__(
        self,
        *,
        session_id: str,
        entry: dict[str, Any],
        start_level: str,
        repo: LevelRepository,
        use_mock: bool = False,
        on_state_changed: Optional[Callable[[str], Awaitable[None]]] = None,
    ) -> None:
        self.session_id = session_id
        self.entry = entry
        self.start_level = start_level
        self.repo = repo
        self.use_mock = use_mock
        self.on_state_changed = on_state_changed

        self.world = LockstepWorld(start_level, repo.get_level)
        self._task: Optional[asyncio.Task[None]] = None
        self._call_tasks: dict[str, asyncio.Task[None]] = {}
        self._question_tasks: dict[str, asyncio.Task[None]] = {}
        self._question_check_counter: int = 0
        self._call_bound_steps: dict[tuple[str, int], list[ScheduledEvent]] = {}
        self._call_sent_inbox: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self._call_sent_wake: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self._stopped = False
        self._last_touch = time.monotonic()
        self._debug_log: list[dict[str, Any]] = []
        self._version_animations: dict[int, list[dict[str, Any]]] = {}

        start_room = self.world.rooms[start_level]
        bodies = start_room.player_bodies()
        members = mp.ensure_members(entry)
        if bodies and members:
            members[0]["body"] = bodies[0]

    def touch(self) -> None:
        self._last_touch = time.monotonic()

    def current_room_id(self, actor: Optional[str] = None) -> str:
        if actor:
            room = self.world.room_of(actor)
            if room is not None:
                return room.room_id
        members = mp.ensure_members(self.entry)
        if members:
            room = self.world.room_of(str(members[0].get("body") or ""))
            if room is not None:
                return room.room_id
        return self.start_level

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stopped = False
        self._task = asyncio.create_task(self._loop(), name=f"lockstep-{self.session_id}")

    async def stop(self) -> None:
        self._stopped = True
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        for task in list(self._call_tasks.values()) + list(self._question_tasks.values()):
            task.cancel()
        self._call_tasks.clear()
        self._question_tasks.clear()

    def _bump_version(self, anims: list[dict[str, Any]]) -> int:
        v = int(self.entry.get("world_version", 0) or 0) + 1
        self.entry["world_version"] = v
        self.entry["turn"] = int(self.entry.get("turn", 1) or 1) + (1 if anims else 0)
        if anims:
            self._version_animations[v] = list(anims)
            if len(self._version_animations) > 20:
                oldest = sorted(self._version_animations.keys())[:-20]
                for k in oldest:
                    self._version_animations.pop(k, None)
        return v

    async def _push(self) -> None:
        if self.on_state_changed is not None:
            await self.on_state_changed(self.session_id)

    def enqueue_player_command(self, text: str, actor: str) -> None:
        self.touch()
        room = self.world.room_of(actor)
        if room is None:
            return
        room.enqueue_command(actor, text)
        self._bump_version([])

    async def step_player(self, direction: Any, actor: str) -> dict[str, Any]:
        self.touch()
        room = self.world.room_of(actor)
        if room is None:
            return {"ok": False, "blocked": True, "queued": False, "cooldown_ms": 0}
        res = room.handle_arrow_step(actor, direction)
        if res.get("ok"):
            anims = room.drain_animations()
            self._bump_version(anims)
            await self._push()
        return res

    def add_joined_player(self, member: dict[str, Any], join_text: str) -> None:
        self.touch()
        members = mp.ensure_members(self.entry)
        host_body = str(members[0].get("body") or "") if members else ""
        room = self.world.room_of(host_body) or self.world.rooms[self.start_level]
        body_key = str(member.get("body") or f"Player_{len(members)}")
        inv_key = str(member.get("inventory") or f"Inventory_{len(members)}")
        player_name = str(member.get("name") or f"Player {len(members)}")

        template_body = copy.deepcopy(room.board.objects.get(host_body) or {})
        template_body["state"] = f"ControlledBy: {player_name}; health: 15/15"
        template_body["ControlledBy"] = player_name
        template_body["InventoryKey"] = inv_key
        template_body.setdefault("RigidBody", True)
        template_body.setdefault("Speed", 1.0)
        template_body.setdefault("z_index", 3)

        room.board.objects[body_key] = template_body
        room.board.objects[inv_key] = {
            "state": f"ControlledBy: {player_name}; empty - you can summon an item!",
            "ControlledBy": player_name,
            "in_grid": False,
        }

        host_pos = room.board.find_actor(host_body) or (room.board.rows // 2, room.board.cols // 2)
        candidates = [
            (r, c)
            for r in range(room.board.rows)
            for c in range(room.board.cols)
            if room.board.is_walkable(r, c, body_key, room.mark_object_keys)
        ]
        candidates.sort(key=lambda p: abs(p[0] - host_pos[0]) + abs(p[1] - host_pos[1]))
        if candidates:
            room.board.place(body_key, candidates[0][0], candidates[0][1])
            self.world.actor_room[body_key] = room.room_id

        room.inbox.append({
            "kind": "notice",
            "name": "player_joined",
            "actor": body_key,
            "player": player_name,
            "note": join_text,
            "at": round(room.clock.world_time, 2),
        })
        room._mark_state_changed()
        self._bump_version([])

    def _launch_question_check(self, room: RoomSim) -> None:
        existing = self._question_tasks.get(room.room_id)
        if existing is not None and not existing.done():
            return
        questions = room.all_wake_questions()
        if not questions:
            return
        room.record_question_check(room.clock.world_time)
        checked_revision = room.state_revision
        check_idx = self._question_check_counter
        self._question_check_counter += 1
        prompt = build_wake_question_prompt(room_id=room.room_id, board=room.board, questions=questions)

        async def _run_q() -> None:
            matched, tel = await run_wake_question_check(
                session_id=self.session_id,
                room_id=room.room_id,
                check_index=check_idx,
                prompt=prompt,
                questions=questions,
                config=room.config,
                use_mock=self.use_mock,
            )
            if not tel.error:
                room.confirm_question_check(checked_revision)
            if matched and not tel.error and room.clock.is_dormant:
                for q in matched:
                    room.add_wake_reason({"kind": "watch", "question": q})
            self._record_debug(
                tel=tel,
                prompt=prompt,
                kind="lockstep_question",
                role=f"lockstep · question · {room.room_id}",
                command=f"lockstep-question:{room.room_id}",
            )
            if len(self._debug_log) > 40:
                self._debug_log = self._debug_log[-40:]

        self._question_tasks[room.room_id] = asyncio.create_task(
            _run_q(), name=f"lockstep-q-{self.session_id}-{room.room_id}-{check_idx}"
        )

    def _launch_call_for_room(self, room: RoomSim) -> None:
        call = room.clock.begin_call()
        takeover_at = call.takeover_at
        horizon_end = round(takeover_at + room.config.horizon_s, 4)

        bound_steps = room.bind_queued_steps_to_takeover(takeover_at)
        self._call_bound_steps[(room.room_id, call.call_index)] = bound_steps

        projected_board, projected_moves, committed_in_window = room.project_to(
            takeover_at, extra_events=bound_steps
        )
        sent_inbox = room.drain_inbox()
        self._call_sent_inbox[(room.room_id, call.call_index)] = sent_inbox
        sent_wake = room.drain_wake_reasons()
        self._call_sent_wake[(room.room_id, call.call_index)] = sent_wake
        if not sent_wake:
            wake_reason: Any = None
        elif len(sent_wake) == 1:
            wake_reason = sent_wake[0]
        else:
            wake_reason = sent_wake

        open_cmds = [
            {"id": c.id, "actor": c.actor, "text": c.text, "received_at": c.received_at}
            for c in room.open_commands.values()
        ]
        prompt = build_lockstep_prompt(
            room_id=room.room_id,
            level_data=room.level_data,
            library=room.library,
            mark_specs=room.mark_specs,
            send_time=call.send_time,
            takeover_at=takeover_at,
            horizon_end=horizon_end,
            cutoff_min=room.config.cutoff_min_s,
            cutoff_max=room.config.cutoff_max_s,
            projected_board=projected_board,
            projected_movements=projected_moves,
            committed_in_window=committed_in_window,
            recent_events=room.recent_events,
            open_commands=open_cmds,
            inbox=sent_inbox,
            wake_reason=wake_reason,
        )

        timeout_s = max(0.5, round(call.next_send_at - call.send_time, 3))

        async def _run() -> None:
            plan, tel = await run_lockstep_model_call(
                session_id=self.session_id,
                room_id=room.room_id,
                call_index=call.call_index,
                prompt=prompt,
                takeover_at=takeover_at,
                config=room.config,
                timeout_s=timeout_s,
                use_mock=self.use_mock,
            )
            failed = bool(tel.error) or (not self.use_mock and not tel.raw_reply)
            if failed:
                saved = self._call_sent_inbox.pop((room.room_id, call.call_index), [])
                room.requeue_inbox(saved)
                room.requeue_wake_reasons(self._call_sent_wake.pop((room.room_id, call.call_index), []))
            else:
                self._call_sent_inbox.pop((room.room_id, call.call_index), None)
                self._call_sent_wake.pop((room.room_id, call.call_index), None)

            room.clock.deliver_reply(call.call_index, plan, failed=failed)
            self._record_debug(
                tel=tel,
                prompt=prompt,
                kind="lockstep_main",
                role=f"lockstep · main · {room.room_id}",
                command=f"lockstep:{room.room_id}",
            )

        self._call_tasks[room.room_id] = asyncio.create_task(
            _run(), name=f"lockstep-call-{self.session_id}-{room.room_id}-{call.call_index}"
        )

    async def _loop(self) -> None:
        last_real = time.monotonic()
        last_countdown_push = last_real
        while not self._stopped:
            await asyncio.sleep(0.05)
            now_real = time.monotonic()
            dt = min(0.25, max(0.0, now_real - last_real))
            last_real = now_real

            if now_real - self._last_touch > 600.0:
                continue

            changed = False
            all_anims: list[dict[str, Any]] = []

            for room in list(self.world.rooms.values()):
                if not room.has_players():
                    continue

                was_frozen = room.clock.frozen
                was_phase = room.clock.phase
                room.clock.advance_real_time(dt)
                if room.clock.frozen != was_frozen:
                    changed = True

                # If a 429/slow call reached the next scheduled send budget (P - c), skip it cleanly.
                if room.clock.freeze_exceeded_next_send() and room.clock.in_flight is not None:
                    stale = room.clock.in_flight
                    task = self._call_tasks.pop(room.room_id, None)
                    if task is not None and not task.done():
                        task.cancel()
                    saved = self._call_sent_inbox.pop((room.room_id, stale.call_index), [])
                    room.requeue_inbox(saved)
                    room.requeue_wake_reasons(self._call_sent_wake.pop((room.room_id, stale.call_index), []))
                    room.clock.deliver_reply(
                        stale.call_index,
                        RoomPlan(takeover_at=stale.takeover_at, next_judgment_mode="now"),
                        failed=True,
                    )
                    changed = True

                # Apply takeover at fixed world time s + c when reply is ready.
                ready = room.clock.ready_for_takeover()
                if ready is not None and isinstance(ready.plan, RoomPlan):
                    bound_steps = self._call_bound_steps.pop((room.room_id, ready.call_index), [])
                    room.apply_takeover(ready.plan, bound_steps=bound_steps)
                    room.advance_to(room.clock.world_time, record_for_display=True)
                    if not ready.failed:
                        room.apply_next_judgment(ready.plan)
                    changed = True

                # Advance deterministic simulation up to current world_time.
                room.advance_to(room.clock.world_time, record_for_display=True)
                anims = room.drain_animations()
                if anims:
                    all_anims.extend(anims)
                    changed = True

                # Fire model-set alarm when due while dormant.
                if room.clock.alarm_due():
                    room.add_wake_reason({"kind": "scheduled_check"})
                    room.clock.wake(room.clock.world_time)
                    changed = True

                # Wake from dormant on notices, outcomes, commands, interruptions, or wake questions.
                if room.clock.is_dormant and room.has_wake_trigger():
                    room.clock.wake(room.clock.world_time)
                    changed = True

                # While dormant, run throttled wake-question check ONLY if board/state changed.
                if room.should_check_questions(room.clock.world_time):
                    self._launch_question_check(room)

                # Start scheduled call at w + k * P.
                if room.clock.should_start_call(room.has_players()):
                    self._launch_call_for_room(room)

                if room.clock.phase != was_phase or room.dirty:
                    room.dirty = False
                    changed = True

            transfers = self.world.process_pending_transfers()
            if transfers:
                changed = True

            if changed:
                self._bump_version(all_anims)
                last_countdown_push = now_real
                await self._push()
            elif now_real - last_countdown_push >= 0.5:
                if any(r.has_players() and r.clock.is_scheduled for r in self.world.rooms.values()):
                    last_countdown_push = now_real
                    await self._push()

    def _record_debug(
        self,
        *,
        tel: Any,
        prompt: str,
        kind: str,
        role: str,
        command: str,
    ) -> None:
        """Player debug records in the shared debug_call shape, one per provider attempt."""
        if not player_debug_enabled():
            return
        attempts = list(getattr(tel, "attempts", None) or [])
        if not attempts:
            self._debug_log.append(debug_call(
                kind=kind, command=command, role=role, model=tel.model, prompt=prompt,
                response=tel.raw_reply, error=tel.error, latency_ms=round(tel.latency_s * 1000.0, 1),
                escalated=None, usage=getattr(tel, "usage", None),
            ))
        for att in attempts:
            self._debug_log.append(debug_call(
                kind=kind,
                command=command,
                role=role if len(attempts) == 1 else f"{role} · attempt {att.attempt}",
                model=tel.model,
                prompt=prompt,
                response=att.response,
                error=att.error,
                latency_ms=round(att.latency_ms, 1),
                escalated=None,
                usage=att.usage,
            ))
        if len(self._debug_log) > 40:
            self._debug_log = self._debug_log[-40:]

    def drain_debug(self) -> list[dict[str, Any]]:
        out = list(self._debug_log)
        self._debug_log.clear()
        return out

    def build_render_state_for(self, member: dict[str, Any]) -> RenderState:
        actor = str(member.get("body") or "")
        room = self.world.room_of(actor) or self.world.rooms[self.start_level]
        version = int(self.entry.get("world_version", 1) or 1)
        session_data = {
            "grid": room.board.grid,
            "objects": room.board.objects,
            "level_name": room.room_id,
            "player_instructions": str(room.level_data.get("PlayerInstructions", "") or ""),
            "sprite_style": str(room.level_data.get("SpriteStyle", "") or ""),
            "sprite_urls": {},
            "sprite_high_urls": {},
        }
        narrative = room.player_narrations.get(actor, "")
        state = build_render_state(
            session_id=self.session_id,
            turn_number=int(self.entry.get("turn", 1) or 1),
            session_data=session_data,
            narrative=narrative,
            has_ended=room.has_ended,
            has_won=room.has_won,
            has_lost=room.has_lost,
            new_level="",
        )
        state.live_clock = False
        state.multiplayer = True
        state.primitives_mode = True
        state.lockstep_mode = True
        state.lockstep_phase = room.clock.phase
        state.next_call_in_s = room.clock.seconds_until_next_call()
        state.world_frozen = room.clock.frozen
        q_step = room.queued_steps.get(actor)
        state.queued_step = (
            {"actor": actor, "from": q_step["from"], "to": q_step["to"], "direction": q_step["direction"]}
            if q_step is not None
            else None
        )
        state.narrative_salience = room.player_salience.get(actor, "normal")
        state.ambient_narrative = room.ambient_narrative
        state.step_animations = list(self._version_animations.get(version, []))
        open_cmd = room.open_commands.get(actor)
        state.pending_actions = open_cmd.text if open_cmd else ""
        state.queued_commands = [open_cmd.text] if open_cmd else []
        state.suggestion = state.pending_actions
        state.debug = self.drain_debug()
        return state
