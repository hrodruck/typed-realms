from __future__ import annotations

import copy
import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

CallType = Literal["command", "refill", "arrival"]
EventKind = Literal["intent", "consequence"]
CommandKind = Literal["command", "arrival", "message"]


def snap_time(t: float, step: float = 0.5) -> float:
    """Round a timestamp to the nearest clock step (default 0.5 s)."""
    return round(round(t / step) * step, 4)


def snap_up(t: float, step: float = 0.5) -> float:
    """Round a timestamp up to the next clock step."""
    return round(math.ceil((t - 1e-9) / step) * step, 4)


@dataclass
class CallProfile:
    provider: str = "cerebras"
    model: str = "inkling-2-small"
    reasoning_effort: str = "medium"
    cutoff_s: float = 4.5
    max_completion_tokens: int = 16000
    horizon_s: float = 12.0
    refill_threshold_s: float = 6.0


@dataclass
class TimelineConfig:
    tick_step_s: float = 0.5
    danger_lead_s: float = 4.5
    profiles: dict[CallType, CallProfile] = field(
        default_factory=lambda: {
            "command": CallProfile(
                provider="cerebras",
                model="inkling-2-small",
                reasoning_effort="medium",
                cutoff_s=4.5,
                max_completion_tokens=16000,
                horizon_s=12.0,
                refill_threshold_s=6.0,
            ),
            "arrival": CallProfile(
                provider="cerebras",
                model="inkling-2-small",
                reasoning_effort="medium",
                cutoff_s=4.5,
                max_completion_tokens=16000,
                horizon_s=12.0,
                refill_threshold_s=6.0,
            ),
            "refill": CallProfile(
                provider="cerebras",
                model="inkling-2-small",
                reasoning_effort="low",
                cutoff_s=3.0,
                max_completion_tokens=12000,
                horizon_s=12.0,
                refill_threshold_s=6.0,
            ),
        }
    )

    def profile_for(self, call_type: CallType) -> CallProfile:
        return self.profiles[call_type]


@dataclass
class CommandEntry:
    id: str
    send_time: float
    actor: str
    text: str
    kind: CommandKind = "command"
    payload: dict[str, Any] = field(default_factory=dict)
    consumed: bool = False
    cancelled: bool = False


@dataclass
class TimelineEvent:
    id: str
    at: float
    kind: EventKind
    actor: str
    perceivers: list[str] = field(default_factory=lambda: ["all"])
    narration: str | dict[str, str] = ""
    object_updates: dict[str, Any] = field(default_factory=dict)
    grid_delta: dict[str, str] = field(default_factory=dict)
    ending_status: dict[str, Any] = field(default_factory=dict)
    cross_room: list[dict[str, Any]] = field(default_factory=list)
    source_command_ids: list[str] = field(default_factory=list)
    dangerous: bool = False

    def narration_for(self, actor: str) -> Optional[str]:
        if "all" not in self.perceivers and actor not in self.perceivers:
            return None
        if isinstance(self.narration, dict):
            return self.narration.get(actor) or self.narration.get("all") or ""
        return self.narration


@dataclass
class InFlightCall:
    call_id: str
    room_id: str
    call_type: CallType
    started_at: float
    cutoff: float
    append_from: float
    horizon_target: float
    command_ids: list[str]
    commands: list[CommandEntry]
    elapsed_since_active_s: float = 0.0
    is_redo: bool = False


@dataclass
class CallContext:
    call: InFlightCall
    profile: CallProfile
    projected_objects: dict[str, Any]
    projected_grid: list[list[str]]
    behaviors: str
    locked_events: list[TimelineEvent]
    existing_future_events: list[TimelineEvent]
    pending_commands: list[CommandEntry]
    now: float
    reference_time: float
    cutoff: float
    horizon_target: float
    elapsed_since_active_s: float = 0.0


@dataclass
class PlaybackRecord:
    room_id: str
    played_at: float
    event: TimelineEvent
    narrations: dict[str, str]


@dataclass
class CallCompletionResult:
    status: Literal["applied", "late_shifted", "late_discarded_redo"]
    call_id: str
    room_id: str
    call_type: CallType
    cutoff: float
    returned_at: float
    shift_s: float = 0.0
    cutoff_violations: int = 0
    events_applied: int = 0
    events_played_in_gap: int = 0


def apply_delta_to_state(
    objects: dict[str, Any],
    grid: list[list[str]],
    event: TimelineEvent,
) -> tuple[dict[str, Any], list[list[str]]]:
    """Pure, deterministic delta application; server makes no world decisions."""
    removed: list[str] = []
    if isinstance(event.object_updates, dict):
        for name, val in event.object_updates.items():
            if val is None:
                objects.pop(name, None)
                removed.append(name)
            elif isinstance(val, dict):
                if name in objects and isinstance(objects[name], dict):
                    objects[name].update(val)
                else:
                    objects[name] = copy.deepcopy(val)

    if isinstance(event.grid_delta, dict):
        for coord, cell_val in event.grid_delta.items():
            try:
                parts = [int(p.strip()) for p in str(coord).strip("()[] ").split(",")]
                if len(parts) == 2:
                    r, c = parts
                    if 0 <= r < len(grid) and 0 <= c < len(grid[r]):
                        grid[r][c] = str(cell_val)
            except (ValueError, TypeError):
                continue

    if removed:
        gone = set(removed)
        for r, row in enumerate(grid):
            for c, cell in enumerate(row):
                tokens = [t for t in str(cell).split(";") if t]
                if any(t in gone for t in tokens):
                    kept = [t for t in tokens if t not in gone]
                    grid[r][c] = ";".join(kept) if kept else "Floor"

    return objects, grid


@dataclass
class RoomState:
    room_id: str
    objects: dict[str, Any]
    grid: list[list[str]]
    behaviors: str
    players: set[str] = field(default_factory=set)
    last_active_at: float = 0.0
    command_queue: list[CommandEntry] = field(default_factory=list)
    schedule: list[TimelineEvent] = field(default_factory=list)
    played_history: list[tuple[float, TimelineEvent]] = field(default_factory=list)
    horizon_until: float = 0.0
    in_flight: Optional[InFlightCall] = None
    needs_redo: bool = False
    redo_commands: list[CommandEntry] = field(default_factory=list)

    def pending_commands(self, now: float) -> list[CommandEntry]:
        return [
            c
            for c in self.command_queue
            if not c.consumed and not c.cancelled and c.send_time <= now + 1e-9
        ]

    def has_pending_arrival(self, now: float) -> bool:
        return any(c.kind == "arrival" for c in self.pending_commands(now))

    def has_pending_command(self, now: float) -> bool:
        return bool(self.pending_commands(now)) or self.needs_redo

    def project_state_at(self, t: float) -> tuple[dict[str, Any], list[list[str]], list[TimelineEvent]]:
        objs = copy.deepcopy(self.objects)
        grid = copy.deepcopy(self.grid)
        locked: list[TimelineEvent] = []
        for ev in sorted(self.schedule, key=lambda e: e.at):
            if ev.at <= t + 1e-9:
                apply_delta_to_state(objs, grid, ev)
                locked.append(ev)
        return objs, grid, locked


class TimelineWorld:
    """Global shared-clock coordinator for timeline rooms."""

    def __init__(self, config: Optional[TimelineConfig] = None):
        self.config = config or TimelineConfig()
        self.now: float = 0.0
        self.rooms: dict[str, RoomState] = {}
        self.playback_log: list[PlaybackRecord] = []
        self.empty_schedule_ticks: int = 0
        self.occupied_ticks: int = 0

    def add_room(
        self,
        room_id: str,
        objects: dict[str, Any],
        grid: list[list[str]],
        behaviors: str,
        players: Optional[set[str]] = None,
    ) -> RoomState:
        room = RoomState(
            room_id=room_id,
            objects=copy.deepcopy(objects),
            grid=copy.deepcopy(grid),
            behaviors=behaviors,
            players=set(players or set()),
            last_active_at=self.now,
            horizon_until=self.now,
        )
        self.rooms[room_id] = room
        return room

    def enqueue_command(
        self,
        room_id: str,
        actor: str,
        text: str,
        send_time: Optional[float] = None,
        kind: CommandKind = "command",
        payload: Optional[dict[str, Any]] = None,
    ) -> CommandEntry:
        room = self.rooms[room_id]
        entry = CommandEntry(
            id=f"cmd_{uuid.uuid4().hex[:8]}",
            send_time=self.now if send_time is None else float(send_time),
            actor=actor,
            text=text,
            kind=kind,
            payload=dict(payload or {}),
        )
        room.command_queue.append(entry)
        return entry

    def overwrite_command(
        self,
        room_id: str,
        actor: str,
        new_text: str,
        send_time: Optional[float] = None,
    ) -> CommandEntry:
        """Overwrite any unconsumed command from actor in this room with a new one."""
        self.cancel_command(room_id, actor)
        return self.enqueue_command(room_id, actor, new_text, send_time=send_time, kind="command")

    def cancel_command(self, room_id: str, actor: str) -> int:
        """Cancel all unconsumed, uncancelled commands from actor in this room."""
        room = self.rooms[room_id]
        n = 0
        for c in room.command_queue:
            if c.actor == actor and not c.consumed and not c.cancelled and c.kind == "command":
                c.cancelled = True
                n += 1
        return n

    def _route_cross_room(self, source_room: RoomState, ev: TimelineEvent, played_at: float) -> None:
        # Handle explicit cross_room timed messages
        for msg in ev.cross_room or []:
            target = str(msg.get("target_room") or "").replace(".json", "").strip()
            if not target or target not in self.rooms:
                continue
            deliver_at = float(msg.get("deliver_at", played_at))
            kind: CommandKind = "arrival" if msg.get("kind") == "arrival" else "message"
            actor = str(msg.get("actor") or ev.actor or "PlayerBody")
            text = str(msg.get("message") or "")
            carried = {}
            for k in msg.get("persistency_keys") or []:
                if k in source_room.objects:
                    carried[k] = copy.deepcopy(source_room.objects[k])
            if kind == "arrival" and actor in source_room.players:
                source_room.players.discard(actor)
                self.rooms[target].players.add(actor)
            self.enqueue_command(
                target,
                actor=actor,
                text=text,
                send_time=max(played_at, deliver_at),
                kind=kind,
                payload={"from_room": source_room.room_id, "carried_objects": carried},
            )

        # Handle v2-compatible ending_status.NewLevel transitions
        end = ev.ending_status or {}
        new_level = str(end.get("NewLevel") or "").replace(".json", "").strip()
        if new_level and new_level in self.rooms:
            keys = list(end.get("PersistencyKeys") or [])
            carried = {k: copy.deepcopy(source_room.objects[k]) for k in keys if k in source_room.objects}
            actor = ev.actor if ev.actor in source_room.players else (next(iter(source_room.players), "PlayerBody"))
            source_room.players.discard(actor)
            self.rooms[new_level].players.add(actor)
            self.enqueue_command(
                new_level,
                actor=actor,
                text=str(end.get("MessageToNewLevel") or f"{actor} arrived from {source_room.room_id}."),
                send_time=played_at,
                kind="arrival",
                payload={"from_room": source_room.room_id, "carried_objects": carried, "persistency_keys": keys},
            )

    def step_clock(self) -> list[PlaybackRecord]:
        """Advance the global clock by one tick_step_s and play all due events."""
        self.now = round(self.now + self.config.tick_step_s, 4)
        played: list[PlaybackRecord] = []
        for room in self.rooms.values():
            if room.players and not room.has_pending_arrival(self.now):
                room.last_active_at = self.now
                self.occupied_ticks += 1
                if room.horizon_until < self.now - 1e-9 and not room.schedule:
                    self.empty_schedule_ticks += 1

            due = [e for e in room.schedule if e.at <= self.now + 1e-9]
            if not due:
                continue
            due.sort(key=lambda e: e.at)
            room.schedule = [e for e in room.schedule if e.at > self.now + 1e-9]
            for ev in due:
                apply_delta_to_state(room.objects, room.grid, ev)
                room.played_history.append((self.now, ev))
                narrations: dict[str, str] = {}
                for p in room.players:
                    txt = ev.narration_for(p)
                    if txt:
                        narrations[p] = txt
                rec = PlaybackRecord(room_id=room.room_id, played_at=self.now, event=ev, narrations=narrations)
                played.append(rec)
                self.playback_log.append(rec)
                self._route_cross_room(room, ev, self.now)
        return played

    def advance_to(self, target_now: float) -> list[PlaybackRecord]:
        all_played: list[PlaybackRecord] = []
        while self.now + self.config.tick_step_s <= target_now + 1e-9:
            all_played.extend(self.step_clock())
        return all_played

    def pick_next_call(self) -> Optional[tuple[str, CallType]]:
        """Choose the next call across all rooms: arrival > command/redo > refill.

        Enforces one call in flight per room and never refills empty rooms.
        """
        arrivals: list[str] = []
        commands: list[str] = []
        refills: list[tuple[float, str]] = []

        for room_id, room in self.rooms.items():
            if room.in_flight is not None:
                continue
            if room.has_pending_arrival(self.now):
                arrivals.append(room_id)
                continue
            if room.has_pending_command(self.now):
                commands.append(room_id)
                continue
            if room.players:
                prof = self.config.profile_for("refill")
                remaining = room.horizon_until - self.now
                if remaining <= prof.refill_threshold_s + 1e-9:
                    refills.append((remaining, room_id))

        if arrivals:
            return (arrivals[0], "arrival")
        if commands:
            return (commands[0], "command")
        if refills:
            refills.sort()
            return (refills[0][1], "refill")
        return None

    def start_call(self, room_id: str, call_type: CallType) -> CallContext:
        room = self.rooms[room_id]
        if room.in_flight is not None:
            raise RuntimeError(f"Room {room_id} already has a call in flight")

        profile = self.config.profile_for(call_type)
        cutoff = snap_up(self.now + profile.cutoff_s, self.config.tick_step_s)
        horizon_target = snap_up(self.now + profile.horizon_s, self.config.tick_step_s)

        pending: list[CommandEntry] = []
        is_redo = False
        elapsed_since_active = 0.0

        if call_type in ("command", "arrival"):
            if room.needs_redo:
                is_redo = True
                pending.extend(room.redo_commands)
                room.redo_commands = []
                room.needs_redo = False
            fresh = room.pending_commands(self.now)
            for c in fresh:
                c.consumed = True
                # Apply carried objects from arrival into room objects before projection
                if c.kind == "arrival":
                    for k, v in (c.payload.get("carried_objects") or {}).items():
                        room.objects[k] = copy.deepcopy(v)
                    elapsed_since_active = max(0.0, self.now - room.last_active_at)
                    room.last_active_at = self.now
            pending.extend(fresh)
            append_from = cutoff
            reference_time = cutoff
        else:
            # Refill appends from the end of the current schedule (at least cutoff)
            append_from = max(cutoff, snap_time(room.horizon_until, self.config.tick_step_s))
            reference_time = append_from
            horizon_target = max(horizon_target, snap_up(append_from + profile.refill_threshold_s, self.config.tick_step_s))

        proj_objects, proj_grid, locked_events = room.project_state_at(reference_time)
        existing_future = [
            ev for ev in sorted(room.schedule, key=lambda e: e.at) if ev.at > reference_time + 1e-9
        ]

        call = InFlightCall(
            call_id=f"call_{uuid.uuid4().hex[:8]}",
            room_id=room_id,
            call_type=call_type,
            started_at=self.now,
            cutoff=cutoff,
            append_from=append_from,
            horizon_target=horizon_target,
            command_ids=[c.id for c in pending],
            commands=list(pending),
            elapsed_since_active_s=elapsed_since_active,
            is_redo=is_redo,
        )
        room.in_flight = call

        return CallContext(
            call=call,
            profile=profile,
            projected_objects=proj_objects,
            projected_grid=proj_grid,
            behaviors=room.behaviors,
            locked_events=locked_events,
            existing_future_events=existing_future,
            pending_commands=pending,
            now=self.now,
            reference_time=reference_time,
            cutoff=cutoff,
            horizon_target=horizon_target,
            elapsed_since_active_s=elapsed_since_active,
        )

    def complete_call(
        self,
        call: InFlightCall,
        events: list[TimelineEvent],
        horizon_until: Optional[float] = None,
        returned_at: Optional[float] = None,
    ) -> CallCompletionResult:
        room = self.rooms[call.room_id]
        if room.in_flight is None or room.in_flight.call_id != call.call_id:
            raise RuntimeError(f"Unexpected call completion {call.call_id} for room {call.room_id}")
        room.in_flight = None

        ret = self.now if returned_at is None else float(returned_at)

        # Enforce present lock: drop any model event scheduled before call.cutoff
        valid_events: list[TimelineEvent] = []
        cutoff_violations = 0
        min_at = call.append_from if call.call_type == "refill" else call.cutoff
        for ev in events:
            ev.at = snap_time(ev.at, self.config.tick_step_s)
            if ev.at < call.cutoff - 1e-9:
                cutoff_violations += 1
                continue
            if call.call_type == "refill" and ev.at < min_at - 1e-9:
                cutoff_violations += 1
                continue
            valid_events.append(ev)

        inferred_horizon = max([ev.at for ev in valid_events], default=min_at)
        new_horizon = max(inferred_horizon, float(horizon_until or 0.0), min_at)

        # Late-result check
        if ret > call.cutoff + 1e-9:
            played_in_gap = [
                (t, e)
                for (t, e) in room.played_history
                if call.cutoff - 1e-9 < t <= ret + 1e-9
            ]
            if played_in_gap:
                # Something played in the gap: discard & redo with current state while old schedule plays
                room.needs_redo = True
                if call.commands:
                    room.redo_commands.extend(call.commands)
                return CallCompletionResult(
                    status="late_discarded_redo",
                    call_id=call.call_id,
                    room_id=call.room_id,
                    call_type=call.call_type,
                    cutoff=call.cutoff,
                    returned_at=ret,
                    cutoff_violations=cutoff_violations,
                    events_applied=0,
                    events_played_in_gap=len(played_in_gap),
                )
            # Nothing played in the gap: shift events forward to now
            shift = snap_up(ret - call.cutoff, self.config.tick_step_s)
            for ev in valid_events:
                ev.at = snap_time(ev.at + shift, self.config.tick_step_s)
            new_horizon = snap_time(new_horizon + shift, self.config.tick_step_s)
            self._write_schedule(room, call, valid_events, new_horizon, replace_from=ret)
            return CallCompletionResult(
                status="late_shifted",
                call_id=call.call_id,
                room_id=call.room_id,
                call_type=call.call_type,
                cutoff=call.cutoff,
                returned_at=ret,
                shift_s=shift,
                cutoff_violations=cutoff_violations,
                events_applied=len(valid_events),
                events_played_in_gap=0,
            )

        # On time
        self._write_schedule(room, call, valid_events, new_horizon, replace_from=call.cutoff)
        return CallCompletionResult(
            status="applied",
            call_id=call.call_id,
            room_id=call.room_id,
            call_type=call.call_type,
            cutoff=call.cutoff,
            returned_at=ret,
            cutoff_violations=cutoff_violations,
            events_applied=len(valid_events),
            events_played_in_gap=0,
        )

    def _write_schedule(
        self,
        room: RoomState,
        call: InFlightCall,
        events: list[TimelineEvent],
        new_horizon: float,
        replace_from: float,
    ) -> None:
        if call.call_type in ("command", "arrival"):
            kept = [e for e in room.schedule if e.at < replace_from - 1e-9]
            room.schedule = sorted(kept + events, key=lambda e: e.at)
            room.horizon_until = max(new_horizon, replace_from)
        else:
            room.schedule = sorted(room.schedule + events, key=lambda e: e.at)
            room.horizon_until = max(room.horizon_until, new_horizon)
