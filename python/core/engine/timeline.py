from __future__ import annotations

import copy
import json
import math
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal, Optional

CallType = Literal["player_fast", "reacting", "refill", "primitives"]
EventKind = Literal["intent", "consequence", "cancel"]
CommandKind = Literal["command", "arrival", "message"]


def snap_time(t: float, step: float = 0.5) -> float:
    """Round a timestamp to the nearest clock step (default 0.5 s)."""
    return round(round(t / step) * step, 4)


def snap_up(t: float, step: float = 0.5) -> float:
    """Round a timestamp up to the next clock step."""
    return round(math.ceil((t - 1e-9) / step) * step, 4)


def is_timeline_level(level: Optional[dict[str, Any]]) -> bool:
    """True when a level opts into the Timeline architecture via its top-level Timeline setting."""
    if not isinstance(level, dict):
        return False
    cfg = level.get("Timeline")
    if isinstance(cfg, bool):
        return cfg
    if isinstance(cfg, dict):
        return bool(cfg.get("enabled", True))
    return False


@dataclass
class CallProfile:
    """Per-call-type model settings. cutoff_s is a fixed offset after call start;
    max_completion_tokens is a safety bound (not used to inflate the cutoff)."""

    provider: str = "cerebras"
    model: str = "inkling-2-small"
    reasoning_effort: str = "medium"
    cutoff_s: float = 5.0
    max_completion_tokens: int = 12000
    horizon_s: float = 16.0
    refill_threshold_s: float = 8.5


@dataclass
class TimelineConfig:
    mode: str = "legacy"
    tick_step_s: float = 0.1
    danger_lead_s: float = 0.0  # 0: use the reacting cutoff
    arrival_horizon_s: float = 28.0
    arrival_max_completion_tokens: int = 16000
    prefill_cutoff_s: float = 3.0
    primitives_cutoff_s: float = 2.5
    primitives_cutoff_min_s: float = 1.5
    primitives_cutoff_max_s: float = 5.0
    primitives_horizon_s: float = 16.0
    primitives_max_completion_tokens: int = 3000
    profiles: dict[str, CallProfile] = field(
        default_factory=lambda: {
            "primitives": CallProfile(
                provider="cerebras",
                model="inkling-2-small",
                reasoning_effort="low",
                cutoff_s=2.5,
                max_completion_tokens=3000,
                horizon_s=16.0,
                refill_threshold_s=0.0,
            ),
            "player_fast": CallProfile(
                reasoning_effort="low",
                cutoff_s=1.5,
                max_completion_tokens=3000,
                horizon_s=6.0,
                refill_threshold_s=20.0,
            ),
            "reacting": CallProfile(
                reasoning_effort="medium",
                cutoff_s=4.5,
                max_completion_tokens=12000,
                horizon_s=10.0,
                refill_threshold_s=20.0,
            ),
            "refill": CallProfile(
                provider="openrouter",
                model="moonshotai/kimi-k3.2-flash",
                reasoning_effort="low",
                cutoff_s=16.0,
                max_completion_tokens=12000,
                horizon_s=38.0,
                refill_threshold_s=20.0,
            ),
        }
    )

    @classmethod
    def from_level(cls, level: Optional[dict[str, Any]]) -> "TimelineConfig":
        cfg = cls()
        if not isinstance(level, dict):
            return cfg
        raw = level.get("Timeline")
        if not isinstance(raw, dict):
            return cfg
        if isinstance(raw.get("tick_step_s"), (int, float)) and raw["tick_step_s"] > 0:
            cfg.tick_step_s = float(raw["tick_step_s"])
        player_fast = cfg.profiles["player_fast"]
        reacting = cfg.profiles["reacting"]
        refill = cfg.profiles["refill"]
        player_fast.cutoff_s = float(raw.get("player_fast_cutoff_s", player_fast.cutoff_s))
        player_fast.horizon_s = float(raw.get("player_fast_horizon_s", player_fast.horizon_s))
        if isinstance(raw.get("player_fast_max_completion_tokens"), (int, float)):
            player_fast.max_completion_tokens = int(raw["player_fast_max_completion_tokens"])
        reacting.cutoff_s = float(raw.get("reacting_cutoff_s", reacting.cutoff_s))
        reacting.horizon_s = float(raw.get("reacting_horizon_s", reacting.horizon_s))
        if isinstance(raw.get("reacting_reasoning_effort"), str) and raw["reacting_reasoning_effort"].strip():
            reacting.reasoning_effort = raw["reacting_reasoning_effort"].strip().lower()
        if isinstance(raw.get("arrival_horizon_s"), (int, float)) and raw["arrival_horizon_s"] > 0:
            cfg.arrival_horizon_s = float(raw["arrival_horizon_s"])
        if isinstance(raw.get("arrival_max_completion_tokens"), (int, float)) and raw["arrival_max_completion_tokens"] > 0:
            cfg.arrival_max_completion_tokens = int(raw["arrival_max_completion_tokens"])
        refill.cutoff_s = float(raw.get("refill_cutoff_s", refill.cutoff_s))
        if isinstance(raw.get("refill_provider"), str) and raw["refill_provider"].strip():
            refill.provider = raw["refill_provider"].strip().lower()
        if isinstance(raw.get("refill_model"), str) and raw["refill_model"].strip():
            refill.model = raw["refill_model"].strip()
        if isinstance(raw.get("refill_reasoning_effort"), str) and raw["refill_reasoning_effort"].strip():
            refill.reasoning_effort = raw["refill_reasoning_effort"].strip().lower()
        refill.horizon_s = float(raw.get("refill_horizon_s", refill.horizon_s))
        refill.refill_threshold_s = float(raw.get("refill_threshold_s", refill.refill_threshold_s))
        reacting.refill_threshold_s = refill.refill_threshold_s
        player_fast.refill_threshold_s = refill.refill_threshold_s
        raw_mode = raw.get("Mode") if "Mode" in raw else raw.get("mode")
        if isinstance(raw_mode, str) and raw_mode.strip():
            cfg.mode = raw_mode.strip().lower()
        prim = cfg.profiles["primitives"]
        if isinstance(raw.get("primitives_cutoff_s"), (int, float)) and raw["primitives_cutoff_s"] > 0:
            cfg.primitives_cutoff_s = float(raw["primitives_cutoff_s"])
            prim.cutoff_s = cfg.primitives_cutoff_s
        if isinstance(raw.get("primitives_cutoff_min_s"), (int, float)) and raw["primitives_cutoff_min_s"] > 0:
            cfg.primitives_cutoff_min_s = float(raw["primitives_cutoff_min_s"])
        if isinstance(raw.get("primitives_cutoff_max_s"), (int, float)) and raw["primitives_cutoff_max_s"] > 0:
            cfg.primitives_cutoff_max_s = float(raw["primitives_cutoff_max_s"])
        if isinstance(raw.get("primitives_horizon_s"), (int, float)) and raw["primitives_horizon_s"] > 0:
            cfg.primitives_horizon_s = float(raw["primitives_horizon_s"])
            prim.horizon_s = cfg.primitives_horizon_s
        if isinstance(raw.get("primitives_max_completion_tokens"), (int, float)) and raw["primitives_max_completion_tokens"] > 0:
            cfg.primitives_max_completion_tokens = int(raw["primitives_max_completion_tokens"])
            prim.max_completion_tokens = cfg.primitives_max_completion_tokens
        if isinstance(raw.get("primitives_provider"), str) and raw["primitives_provider"].strip():
            prim.provider = raw["primitives_provider"].strip().lower()
        if isinstance(raw.get("primitives_model"), str) and raw["primitives_model"].strip():
            prim.model = raw["primitives_model"].strip()
        if isinstance(raw.get("primitives_reasoning_effort"), str) and raw["primitives_reasoning_effort"].strip():
            prim.reasoning_effort = raw["primitives_reasoning_effort"].strip().lower()
        return cfg

    @property
    def is_primitives(self) -> bool:
        return self.mode == "primitives"

    def profile_for(self, call_type: CallType) -> CallProfile:
        return self.profiles[call_type]

    def lead_s(self) -> float:
        return self.danger_lead_s or self.profile_for("reacting").cutoff_s


@dataclass
class CommandEntry:
    id: str
    send_time: float
    actor: str
    text: str
    kind: CommandKind = "command"
    payload: dict[str, Any] = field(default_factory=dict)
    done: bool = False
    done_at: Optional[float] = None
    superseded: bool = False
    superseded_count: int = 0
    cancelled: bool = False
    fast_triggered: bool = False
    react_triggered: bool = False

    @property
    def is_open(self) -> bool:
        return not self.done and not self.superseded and not self.cancelled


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
    source_call_type: Optional[CallType] = None
    dangerous: bool = False
    closing_status: str = ""
    salience: str = "normal"
    step_animations: list[dict[str, Any]] = field(default_factory=list)

    def narration_for(self, actor: str) -> Optional[str]:
        if "all" not in self.perceivers and actor not in self.perceivers:
            return None
        if isinstance(self.narration, dict):
            return self.narration.get(actor) or self.narration.get("all") or ""
        return self.narration

    def ends_or_departs(self) -> bool:
        """Structural check: this event moves someone to another room or ends the level."""
        end = self.ending_status or {}
        if str(end.get("NewLevel") or "").strip():
            return True
        if end.get("HasEnded") is True:
            return True
        for msg in self.cross_room or []:
            if isinstance(msg, dict) and msg.get("kind") == "arrival":
                return True
        return False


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
    elapsed_dormant_s: float = 0.0
    first_visit: bool = False
    prefill: bool = False
    target_actor: Optional[str] = None
    followup: bool = False
    excluded_actors: list[str] = field(default_factory=list)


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
    elapsed_dormant_s: float = 0.0
    first_visit: bool = False
    played_since_last_call: list[tuple[float, TimelineEvent]] = field(default_factory=list)
    closing_status: str = ""
    target_actor: Optional[str] = None
    followup: bool = False
    excluded_actors: list[str] = field(default_factory=list)
    open_commands: list[dict[str, Any]] = field(default_factory=list)
    ongoing_primitives: dict[str, str] = field(default_factory=dict)
    future_primitive_events: list[Any] = field(default_factory=list)
    inbox_outcomes: list[dict[str, Any]] = field(default_factory=list)
    inbox_notices: list[dict[str, Any]] = field(default_factory=list)
    required_actors: list[str] = field(default_factory=list)
    movement_library: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class PlaybackRecord:
    room_id: str
    played_at: float
    event: TimelineEvent
    narrations: dict[str, str]


@dataclass
class CallCompletionResult:
    status: Literal["applied", "late_shifted"]
    call_id: str
    room_id: str
    call_type: CallType
    cutoff: float
    returned_at: float
    shift_s: float = 0.0
    cutoff_violations: int = 0
    events_applied: int = 0
    events_played_in_gap: int = 0
    dropped_excluded_events: int = 0
    dropped_refill_overwrites: int = 0
    done_commands_marked: list[str] = field(default_factory=list)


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
    dormant: bool = False
    visited: bool = False
    prefilled: bool = False
    command_queue: list[CommandEntry] = field(default_factory=list)
    schedule: list[TimelineEvent] = field(default_factory=list)
    played_history: list[tuple[float, TimelineEvent]] = field(default_factory=list)
    horizon_until: float = 0.0
    in_flight: Optional[InFlightCall] = None
    fast_in_flight: dict[str, InFlightCall] = field(default_factory=dict)
    needs_followup_react: bool = False
    last_call_started_at: float = 0.0
    primitives: Any = None
    movement_library: dict[str, dict[str, Any]] = field(default_factory=dict)

    def open_commands(self, now: float) -> list[CommandEntry]:
        return [
            c
            for c in self.command_queue
            if c.is_open and c.send_time <= now + 1e-9
        ]

    def pending_commands(self, now: float) -> list[CommandEntry]:
        return [
            c
            for c in self.open_commands(now)
            if not c.react_triggered
        ]

    def pending_fast_commands(self, now: float) -> list[CommandEntry]:
        return [
            c
            for c in self.open_commands(now)
            if c.kind == "command" and not c.fast_triggered
        ]

    def has_scheduled_departure(self) -> bool:
        return any(ev.ends_or_departs() for ev in self.schedule)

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
        self.closing_status: str = ""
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
        movement_library: Any = None,
    ) -> RoomState:
        from core.engine.timeline_primitives import RoomPrimitivesState, resolve_movement_library
        resolved_lib = resolve_movement_library(movement_library)
        room = RoomState(
            room_id=room_id,
            objects=copy.deepcopy(objects),
            grid=copy.deepcopy(grid),
            behaviors=behaviors,
            players=set(players or set()),
            last_active_at=self.now,
            dormant=not players,
            visited=bool(players),
            horizon_until=self.now,
            movement_library=resolved_lib,
        )
        if self.config.is_primitives:
            room.primitives = RoomPrimitivesState(movement_library=resolved_lib)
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
        superseded_n = 0
        if kind == "command":
            for prev in room.command_queue:
                if prev.kind == "command" and prev.actor == actor and prev.is_open:
                    prev.superseded = True
                    superseded_n += 1
        entry = CommandEntry(
            id=f"cmd_{uuid.uuid4().hex[:8]}",
            send_time=self.now if send_time is None else float(send_time),
            actor=actor,
            text=text,
            kind=kind,
            payload=dict(payload or {}),
            superseded_count=superseded_n,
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
        """Replace any open command from actor in this room with a new one."""
        self.cancel_command(room_id, actor)
        return self.enqueue_command(room_id, actor, new_text, send_time=send_time, kind="command")

    def cancel_command(self, room_id: str, actor: str) -> int:
        """Cancel all open commands from actor in this room."""
        room = self.rooms[room_id]
        n = 0
        for c in room.command_queue:
            if c.actor == actor and c.is_open and c.kind == "command":
                c.cancelled = True
                n += 1
        return n

    @staticmethod
    def _parse_behaviors(raw: str) -> dict[str, Any]:
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except (ValueError, TypeError):
            return {}

    def _extract_carried(self, source_room: RoomState, keys: list[str]) -> tuple[dict[str, Any], dict[str, Any]]:
        src_behaviors = self._parse_behaviors(source_room.behaviors)
        carried_objs: dict[str, Any] = {}
        carried_behaviors: dict[str, Any] = {}
        for k in keys:
            if k in source_room.objects:
                carried_objs[k] = copy.deepcopy(source_room.objects[k])
            if k in src_behaviors:
                carried_behaviors[k] = copy.deepcopy(src_behaviors[k])
        return carried_objs, carried_behaviors

    def _route_cross_room(self, source_room: RoomState, ev: TimelineEvent, played_at: float) -> None:
        for msg in ev.cross_room or []:
            if not isinstance(msg, dict):
                continue
            target = str(msg.get("target_room") or "").replace(".json", "").strip()
            if not target or target not in self.rooms:
                continue
            deliver_at = float(msg.get("deliver_at", played_at))
            kind: CommandKind = "arrival" if msg.get("kind") == "arrival" else "message"
            actor = str(msg.get("actor") or ev.actor or "PlayerBody")
            text = str(msg.get("message") or "")
            keys = list(msg.get("persistency_keys") or [])
            carried, carried_behaviors = self._extract_carried(source_room, keys)
            if kind == "arrival" and actor in source_room.players:
                source_room.players.discard(actor)
                self.rooms[target].players.add(actor)
            self.enqueue_command(
                target,
                actor=actor,
                text=text,
                send_time=max(played_at, deliver_at),
                kind=kind,
                payload={
                    "from_room": source_room.room_id,
                    "carried_objects": carried,
                    "carried_behaviors": carried_behaviors,
                    "persistency_keys": keys,
                },
            )

        end = ev.ending_status or {}
        new_level = str(end.get("NewLevel") or "").replace(".json", "").strip()
        if new_level and new_level in self.rooms:
            keys = list(end.get("PersistencyKeys") or [])
            carried, carried_behaviors = self._extract_carried(source_room, keys)
            actor = ev.actor if ev.actor in source_room.players else (next(iter(source_room.players), "PlayerBody"))
            source_room.players.discard(actor)
            self.rooms[new_level].players.add(actor)
            self.enqueue_command(
                new_level,
                actor=actor,
                text=str(end.get("MessageToNewLevel") or f"{actor} arrived from {source_room.room_id}."),
                send_time=played_at,
                kind="arrival",
                payload={
                    "from_room": source_room.room_id,
                    "carried_objects": carried,
                    "carried_behaviors": carried_behaviors,
                    "persistency_keys": keys,
                },
            )

    def step_clock(self) -> list[PlaybackRecord]:
        """Advance the global clock by one tick_step_s and play all due events."""
        self.now = round(self.now + self.config.tick_step_s, 4)
        played: list[PlaybackRecord] = []
        for room in self.rooms.values():
            due_pairs: list[tuple[TimelineEvent, bool]] = []
            if self.config.is_primitives and room.primitives is not None:
                for ev in room.primitives.tick(room, self.now, emit_outcomes=True):
                    due_pairs.append((ev, False))
            if room.schedule:
                legacy_due = [e for e in room.schedule if e.at <= self.now + 1e-9]
                legacy_due.sort(key=lambda e: e.at)
                if legacy_due:
                    room.schedule = [e for e in room.schedule if e.at > self.now + 1e-9]
                    for ev in legacy_due:
                        due_pairs.append((ev, True))
            for ev, apply_delta in due_pairs:
                if apply_delta:
                    apply_delta_to_state(room.objects, room.grid, ev)
                room.played_history.append((self.now, ev))
                narrations: dict[str, str] = {}
                visible_to = {
                    p for p in room.players
                    if "all" in ev.perceivers or p in ev.perceivers
                }
                if ev.closing_status and "PlayerBody" in visible_to:
                    self.closing_status = ev.closing_status
                for p in room.players:
                    txt = ev.narration_for(p)
                    if txt:
                        narrations[p] = txt
                rec = PlaybackRecord(room_id=room.room_id, played_at=self.now, event=ev, narrations=narrations)
                played.append(rec)
                self.playback_log.append(rec)
                self._route_cross_room(room, ev, self.now)

            if room.players:
                if not room.dormant:
                    room.last_active_at = self.now
                self.occupied_ticks += 1
                if room.horizon_until < self.now - 1e-9 and not room.schedule:
                    self.empty_schedule_ticks += 1
            elif not room.dormant:
                room.dormant = True
        return played

    def advance_to(self, target_now: float) -> list[PlaybackRecord]:
        all_played: list[PlaybackRecord] = []
        while self.now + self.config.tick_step_s <= target_now + 1e-9:
            all_played.extend(self.step_clock())
        return all_played

    def _needs_prefill(self, room: RoomState) -> bool:
        return bool(room.players) and not room.prefilled and not room.schedule

    def pick_next_fast_calls(self) -> list[tuple[str, str]]:
        """Pick all (room_id, actor) pairs ready for a fast player-only call.

        One fast call in flight per player actor at a time; multiple players in the
        same room can run concurrently, and a fast call can start even while a refill
        is in flight.
        """
        if self.config.is_primitives or "player_fast" not in self.config.profiles:
            return []
        picks: list[tuple[str, str]] = []
        for room_id, room in self.rooms.items():
            actors_seen: set[str] = set()
            for cmd in room.pending_fast_commands(self.now):
                if cmd.actor in room.fast_in_flight or cmd.actor in actors_seen:
                    continue
                actors_seen.add(cmd.actor)
                picks.append((room_id, cmd.actor))
        return picks

    def pick_next_call(self) -> Optional[tuple[str, CallType]]:
        """Choose the next room-wide call: reactions (commands, arrivals, messages, or
        queued follow-ups), then pre-fill of a freshly started room, then refills.

        One room-wide call in flight per room; empty rooms never refill; no refill past
        a scheduled departure or level end. A room-wide reacting call can start in
        parallel with player_fast calls for the same commands.
        """
        if self.config.is_primitives:
            for room_id, room in self.rooms.items():
                if not room.players:
                    continue
                if room.in_flight is not None or room.primitives is None:
                    continue
                if room.pending_commands(self.now):
                    return (room_id, "primitives")
                if room.primitives.has_wake_items():
                    return (room_id, "primitives")
                if room.players and not room.prefilled:
                    return (room_id, "primitives")
                # Wake if an actor has an open command with no active primitive and no scheduled event
                if room.players and (self.now - room.primitives.last_call_finished_at) >= 1.5:
                    for cmd in room.open_commands(self.now):
                        has_active = cmd.actor in room.primitives.active
                        has_pending = any(ev.actor == cmd.actor for ev in room.primitives.pending_events)
                        if not has_active and not has_pending:
                            return (room_id, "primitives")
            return None

        reacting: list[str] = []
        prefills: list[str] = []
        refills: list[tuple[float, str]] = []

        for room_id, room in self.rooms.items():
            if room.in_flight is not None:
                continue
            pending = room.pending_commands(self.now)
            if pending:
                reacting.append(room_id)
                continue
            if room.needs_followup_react:
                reacting.append(room_id)
                continue
            if room.fast_in_flight:
                # Let active player_fast calls land before starting a refill.
                continue
            if self._needs_prefill(room):
                prefills.append(room_id)
                continue
            if room.players and not room.has_scheduled_departure():
                prof = self.config.profile_for("refill")
                remaining = room.horizon_until - self.now
                if remaining < prof.refill_threshold_s - 1e-9:
                    refills.append((remaining, room_id))

        if reacting:
            return (reacting[0], "reacting")
        if prefills:
            return (prefills[0], "refill")
        if refills:
            refills.sort()
            return (refills[0][1], "refill")
        return None

    def start_call(
        self,
        room_id: str,
        call_type: CallType,
        target_actor: Optional[str] = None,
    ) -> CallContext:
        room = self.rooms[room_id]
        if call_type == "player_fast":
            actor_key = target_actor or "PlayerBody"
            if actor_key in room.fast_in_flight:
                raise RuntimeError(f"Room {room_id} already has a player_fast call in flight for {actor_key}")
        else:
            actor_key = None
            if room.in_flight is not None:
                raise RuntimeError(f"Room {room_id} already has a call in flight")

        if call_type == "primitives":
            return self._start_primitives_call(room_id)

        profile = self.config.profile_for(call_type)
        prefill = (call_type == "refill") and self._needs_prefill(room)
        effective_cutoff_s = self.config.prefill_cutoff_s if prefill else profile.cutoff_s
        cutoff = snap_up(self.now + effective_cutoff_s, self.config.tick_step_s)

        pending: list[CommandEntry] = []
        followup = False
        excluded_actors: list[str] = []

        if call_type == "player_fast":
            fresh = [
                c for c in room.pending_fast_commands(self.now)
                if c.actor == actor_key
            ]
            for c in fresh:
                c.fast_triggered = True
            pending.extend(fresh)
            room.prefilled = True
            append_from = cutoff
            reference_time = cutoff
            horizon_target = snap_up(reference_time + profile.horizon_s, self.config.tick_step_s)
        elif call_type == "reacting":
            has_fast = "player_fast" in self.config.profiles
            fresh = list(room.pending_commands(self.now))
            for c in fresh:
                c.react_triggered = True
                for k, v in (c.payload.get("carried_objects") or {}).items():
                    room.objects[k] = copy.deepcopy(v)
                carried_beh = c.payload.get("carried_behaviors") or {}
                if carried_beh:
                    dest_beh = self._parse_behaviors(room.behaviors)
                    for k, v in carried_beh.items():
                        dest_beh[k] = copy.deepcopy(v)
                    room.behaviors = json.dumps(dest_beh, ensure_ascii=False)
            pending.extend(fresh)
            if has_fast:
                excluded_actors = sorted({c.actor for c in fresh if c.kind == "command"})
            if room.needs_followup_react:
                followup = True
                room.needs_followup_react = False
            room.prefilled = True
            append_from = cutoff
            reference_time = cutoff
            is_arrival = any(c.kind in ("arrival", "message") for c in pending)
            if is_arrival:
                profile = copy.copy(profile)
                profile.max_completion_tokens = self.config.arrival_max_completion_tokens
            react_horizon_s = self.config.arrival_horizon_s if is_arrival else profile.horizon_s
            horizon_target = snap_up(reference_time + react_horizon_s, self.config.tick_step_s)
        else:
            room.prefilled = True
            # Every call rewrites from its cutoff onward.
            append_from = cutoff
            reference_time = cutoff
            # Fixed window ahead of the current time; the model does not choose it.
            horizon_target = snap_up(self.now + profile.horizon_s, self.config.tick_step_s)

        elapsed = 0.0
        first_visit = False
        if room.dormant:
            if room.visited:
                elapsed = max(0.0, self.now - room.last_active_at)
            else:
                first_visit = True
            room.dormant = False
            room.visited = True
            room.last_active_at = self.now

        proj_objects, proj_grid, locked_events = room.project_state_at(reference_time)
        existing_future = [
            ev for ev in sorted(room.schedule, key=lambda e: e.at) if ev.at > reference_time + 1e-9
        ]
        played_since = [(t, ev) for (t, ev) in room.played_history if t > room.last_call_started_at - 1e-9]
        if call_type != "player_fast":
            room.last_call_started_at = self.now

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
            elapsed_dormant_s=elapsed,
            first_visit=first_visit,
            prefill=prefill,
            target_actor=actor_key,
            followup=followup,
            excluded_actors=excluded_actors,
        )
        if call_type == "player_fast":
            room.fast_in_flight[actor_key] = call  # type: ignore[index]
        else:
            room.in_flight = call

        closing_status = self.closing_status
        if "PlayerBody" in room.players:
            for ev in locked_events:
                if ev.closing_status and ("all" in ev.perceivers or "PlayerBody" in ev.perceivers):
                    closing_status = ev.closing_status

        open_cmds = self._build_open_commands_context(room)

        return CallContext(
            closing_status=closing_status,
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
            elapsed_dormant_s=elapsed,
            first_visit=first_visit,
            played_since_last_call=played_since,
            target_actor=actor_key,
            followup=followup,
            excluded_actors=excluded_actors,
            open_commands=open_cmds,
        )

    @staticmethod
    def _short_event_summary(at: float, ev: TimelineEvent) -> dict[str, Any]:
        item: dict[str, Any] = {"at": round(at, 1), "kind": ev.kind, "actor": ev.actor}
        narr = ev.narration if isinstance(ev.narration, str) else str(ev.narration or "")
        narr = narr.replace("\n", " ").strip()
        if narr:
            item["narration"] = narr[:90]
        if ev.object_updates:
            item["objects"] = sorted(ev.object_updates.keys())
        if ev.grid_delta:
            item["moved"] = len(ev.grid_delta)
        return item

    def _build_open_commands_context(self, room: RoomState) -> list[dict[str, Any]]:
        """Build structured open-command summaries with played and scheduled events."""
        out: list[dict[str, Any]] = []
        for c in room.open_commands(self.now):
            played = [
                self._short_event_summary(t, ev)
                for (t, ev) in room.played_history
                if c.id in ev.source_command_ids
                or (c.kind == "command" and ev.actor == c.actor and t >= c.send_time - 1e-9 and not ev.source_command_ids)
            ][-6:]
            scheduled = [
                self._short_event_summary(ev.at, ev)
                for ev in sorted(room.schedule, key=lambda e: e.at)
                if c.id in ev.source_command_ids
                or (c.kind == "command" and ev.actor == c.actor and ev.at >= c.send_time - 1e-9 and not ev.source_command_ids)
            ][:8]
            entry: dict[str, Any] = {
                "id": c.id,
                "kind": c.kind,
                "actor": c.actor,
                "send_time": round(c.send_time, 1),
                "age_s": round(max(0.0, self.now - c.send_time), 1),
                "text": c.text,
            }
            if c.superseded_count:
                entry["replaced_older_commands"] = c.superseded_count
            if c.payload.get("from_room"):
                entry["from_room"] = c.payload.get("from_room")
            if played:
                entry["events_played"] = played
            if scheduled:
                entry["events_scheduled"] = scheduled
            out.append(entry)
        return out

    def complete_call(
        self,
        call: InFlightCall,
        events: list[TimelineEvent],
        horizon_until: Optional[float] = None,
        returned_at: Optional[float] = None,
        done_commands: Optional[list[str]] = None,
    ) -> CallCompletionResult:
        room = self.rooms[call.room_id]
        if call.call_type == "player_fast":
            actor_key = call.target_actor or "PlayerBody"
            active = room.fast_in_flight.get(actor_key)
            if active is None or active.call_id != call.call_id:
                raise RuntimeError(f"Unexpected player_fast completion {call.call_id} for room {call.room_id}")
            room.fast_in_flight.pop(actor_key, None)
        else:
            if room.in_flight is None or room.in_flight.call_id != call.call_id:
                raise RuntimeError(f"Unexpected call completion {call.call_id} for room {call.room_id}")
            room.in_flight = None

        ret = self.now if returned_at is None else float(returned_at)

        valid_events: list[TimelineEvent] = []
        cutoff_violations = 0
        dropped_excluded = 0
        excluded_set = set(call.excluded_actors or ())
        min_at = call.append_from if call.call_type == "refill" else call.cutoff
        for ev in events:
            if call.call_type == "player_fast" and call.target_actor and ev.actor != call.target_actor:
                continue
            if excluded_set and ev.actor in excluded_set:
                dropped_excluded += 1
                continue
            ev.at = snap_time(ev.at, self.config.tick_step_s)
            if ev.at < min_at - 1e-9:
                cutoff_violations += 1
                continue
            ev.source_call_type = call.call_type
            valid_events.append(ev)
        valid_events.sort(key=lambda e: e.at)

        # Mark commands done by structured id only (model decides completion for player commands).
        marked_done: list[str] = []
        done_set = {str(cid).strip() for cid in (done_commands or []) if str(cid).strip()}
        for c in room.command_queue:
            if not c.is_open:
                continue
            # One-shot arrivals/messages close once the reacting call that handled them returns.
            if call.call_type == "reacting" and c.kind != "command" and c.id in call.command_ids:
                c.done = True
                c.done_at = ret
                marked_done.append(c.id)
                continue
            if c.id not in done_set:
                continue
            if call.call_type == "player_fast" and call.target_actor and c.actor != call.target_actor:
                continue
            if excluded_set and c.actor in excluded_set:
                continue
            c.done = True
            c.done_at = ret
            marked_done.append(c.id)

        first_ts = valid_events[0].at if valid_events else min_at
        inferred_horizon = max([ev.at for ev in valid_events], default=min_at)
        new_horizon = max(inferred_horizon, float(horizon_until or 0.0), min_at)

        # If the answer arrived after its own first timestamp, shift it by the overrun.
        if ret > first_ts + 1e-9:
            shift = snap_up(ret - first_ts, self.config.tick_step_s)
            for ev in valid_events:
                ev.at = snap_time(ev.at + shift, self.config.tick_step_s)
            new_horizon = snap_time(new_horizon + shift, self.config.tick_step_s)
            merge_from = snap_time(first_ts + shift, self.config.tick_step_s)
            gap = len([1 for (t, _) in room.played_history if first_ts - 1e-9 < t <= ret + 1e-9])
            dropped_refill = self._write_schedule(room, call, valid_events, new_horizon, merge_from=merge_from)
            return CallCompletionResult(
                status="late_shifted",
                call_id=call.call_id,
                room_id=call.room_id,
                call_type=call.call_type,
                cutoff=call.cutoff,
                returned_at=ret,
                shift_s=shift,
                cutoff_violations=cutoff_violations,
                events_applied=len(valid_events) - dropped_refill,
                events_played_in_gap=gap,
                dropped_excluded_events=dropped_excluded,
                dropped_refill_overwrites=dropped_refill,
                done_commands_marked=marked_done,
            )

        dropped_refill = self._write_schedule(room, call, valid_events, new_horizon, merge_from=first_ts)
        return CallCompletionResult(
            status="applied",
            call_id=call.call_id,
            room_id=call.room_id,
            call_type=call.call_type,
            cutoff=call.cutoff,
            returned_at=ret,
            cutoff_violations=cutoff_violations,
            events_applied=len(valid_events) - dropped_refill,
            dropped_excluded_events=dropped_excluded,
            dropped_refill_overwrites=dropped_refill,
            done_commands_marked=marked_done,
        )

    def _write_schedule(
        self,
        room: RoomState,
        call: InFlightCall,
        events: list[TimelineEvent],
        new_horizon: float,
        merge_from: float,
    ) -> int:
        starts: dict[str, float] = {}
        for e in events:
            starts[e.actor] = min(starts.get(e.actor, e.at), e.at)

        dropped_refill = 0
        prev_schedule = room.schedule
        if call.call_type == "refill":
            # Refills rewrite each included actor from their first event onward,
            # but never replace events written by reacting or player_fast calls.
            protected_until: dict[str, float] = {}
            kept: list[TimelineEvent] = []
            for e in prev_schedule:
                is_protected = e.source_call_type in ("reacting", "player_fast")
                if e.actor not in starts or e.at < starts[e.actor] - 1e-9 or is_protected:
                    kept.append(e)
                    if is_protected and e.actor in starts and e.at >= starts[e.actor] - 1e-9:
                        protected_until[e.actor] = max(protected_until.get(e.actor, -1.0), e.at)
            added: list[TimelineEvent] = []
            for e in events:
                if e.kind == "cancel":
                    continue
                if e.actor in protected_until and e.at <= protected_until[e.actor] + 1e-9:
                    dropped_refill += 1
                    continue
                added.append(e)
            room.schedule = sorted(kept + added, key=lambda e: e.at)
            room.horizon_until = max(new_horizon, max((e.at for e in room.schedule), default=0.0))
            return dropped_refill

        kept = [
            e for e in prev_schedule
            if e.actor not in starts or e.at < starts[e.actor] - 1e-9
        ]
        added = [e for e in events if e.kind != "cancel"]
        room.schedule = sorted(kept + added, key=lambda e: e.at)
        if call.call_type == "player_fast":
            room.horizon_until = max(room.horizon_until, new_horizon)
        else:
            horizon = max(new_horizon, merge_from)
            # Preserve the planned window of actors whose future events remain, unless
            # a replaced actor was the only one extending out to room.horizon_until.
            prev_max_replaced = max((e.at for e in prev_schedule if e.actor in starts), default=0.0)
            prev_max_kept = max((e.at for e in kept if e.actor not in starts), default=0.0)
            if any(e.actor not in starts and e.at > call.cutoff - 1e-9 for e in kept):
                if prev_max_replaced > prev_max_kept + 1e-9:
                    horizon = max(horizon, prev_max_kept)
                else:
                    horizon = max(horizon, room.horizon_until)
            room.horizon_until = horizon
        return 0

    def _start_primitives_call(self, room_id: str) -> CallContext:
        from core.engine.timeline_primitives import living_creatures_on_board

        room = self.rooms[room_id]
        if room.in_flight is not None:
            raise RuntimeError(f"Room {room_id} already has a call in flight")
        prim = room.primitives
        if prim is None:
            raise RuntimeError(f"Room {room_id} is not initialized for primitives mode")

        profile = self.config.profile_for("primitives")
        prefill = not room.prefilled
        cutoff_s = min(1.5, prim.adaptive_cutoff_s(self.config)) if prefill else prim.adaptive_cutoff_s(self.config)
        cutoff = snap_up(self.now + cutoff_s, self.config.tick_step_s)
        horizon_target = snap_up(cutoff + profile.horizon_s, self.config.tick_step_s)

        fresh = list(room.pending_commands(self.now))
        for c in fresh:
            c.react_triggered = True
            for k, v in (c.payload.get("carried_objects") or {}).items():
                room.objects[k] = copy.deepcopy(v)
            carried_beh = c.payload.get("carried_behaviors") or {}
            if carried_beh:
                dest_beh = self._parse_behaviors(room.behaviors)
                for k, v in carried_beh.items():
                    dest_beh[k] = copy.deepcopy(v)
                room.behaviors = json.dumps(dest_beh, ensure_ascii=False)
        room.prefilled = True

        elapsed = 0.0
        first_visit = False
        if room.dormant:
            if room.visited:
                elapsed = max(0.0, self.now - room.last_active_at)
            else:
                first_visit = True
            room.dormant = False
            room.visited = True
            room.last_active_at = self.now

        outcomes, notices = prim.drain_undelivered()
        proj_objects, proj_grid, ongoing_summaries, future_outbox = prim.project_at(
            room, self.now, cutoff, self.config.tick_step_s
        )
        played_since = [(t, ev) for (t, ev) in room.played_history if t > room.last_call_started_at - 1e-9]
        room.last_call_started_at = self.now

        req_set: set[str] = set()
        for c in fresh:
            req_set.add(c.actor)
        for o in outcomes:
            req_set.add(o.actor)
        if fresh or notices or first_visit or prefill:
            for cr in living_creatures_on_board(proj_objects, proj_grid, room.players):
                req_set.add(cr)
        for c in room.open_commands(self.now):
            if c.actor not in ongoing_summaries and not any(ev.actor == c.actor for ev in future_outbox):
                req_set.add(c.actor)
        required_actors = sorted(req_set)

        call = InFlightCall(
            call_id=f"call_{uuid.uuid4().hex[:8]}",
            room_id=room_id,
            call_type="primitives",
            started_at=self.now,
            cutoff=cutoff,
            append_from=cutoff,
            horizon_target=horizon_target,
            command_ids=[c.id for c in fresh],
            commands=list(fresh),
            elapsed_dormant_s=elapsed,
            first_visit=first_visit,
            prefill=prefill,
        )
        room.in_flight = call

        open_cmds = self._build_open_commands_context(room)
        return CallContext(
            closing_status=self.closing_status,
            call=call,
            profile=profile,
            projected_objects=proj_objects,
            projected_grid=proj_grid,
            behaviors=room.behaviors,
            locked_events=[],
            existing_future_events=[],
            pending_commands=fresh,
            now=self.now,
            reference_time=cutoff,
            cutoff=cutoff,
            horizon_target=horizon_target,
            elapsed_dormant_s=elapsed,
            first_visit=first_visit,
            played_since_last_call=played_since,
            open_commands=open_cmds,
            ongoing_primitives=ongoing_summaries,
            future_primitive_events=future_outbox,
            inbox_outcomes=[o.to_dict() for o in outcomes],
            inbox_notices=[n.to_dict() for n in notices],
            required_actors=required_actors,
            movement_library=room.movement_library,
        )

    def apply_streamed_primitive_event(
        self,
        call: InFlightCall,
        ev: Any,
        replaced_actors: set[str],
    ) -> bool:
        """Schedule a single streamed primitive event immediately if its time is still in the future."""
        room = self.rooms[call.room_id]
        prim = room.primitives
        if prim is None:
            return False
        ev.at = snap_time(ev.at, self.config.tick_step_s)
        if ev.at < call.cutoff - 1e-9:
            return False
        if ev.at < self.now - 1e-9:
            ev.at = snap_up(self.now, self.config.tick_step_s)
        prim.add_events([ev], call.cutoff, replaced_actors=replaced_actors)
        return True

    def complete_primitives_call(
        self,
        call: InFlightCall,
        events: list[Any],
        done_commands: Optional[list[str]] = None,
        returned_at: Optional[float] = None,
        streamed_count: int = 0,
        replaced_actors: Optional[set[str]] = None,
    ) -> CallCompletionResult:
        room = self.rooms[call.room_id]
        if room.in_flight is None or room.in_flight.call_id != call.call_id:
            raise RuntimeError(f"Unexpected call completion {call.call_id} for room {call.room_id}")
        room.in_flight = None
        prim = room.primitives
        ret = self.now if returned_at is None else float(returned_at)
        if prim is not None:
            prim.last_call_finished_at = ret

        if replaced_actors is None:
            replaced_actors = set()

        # Apply any events not already scheduled during streaming
        remaining = events[streamed_count:] if streamed_count > 0 else list(events)
        valid: list[Any] = []
        cutoff_violations = 0
        for ev in remaining:
            ev.at = snap_time(ev.at, self.config.tick_step_s)
            if ev.at < call.cutoff - 1e-9:
                cutoff_violations += 1
                continue
            valid.append(ev)
        valid.sort(key=lambda e: e.at)

        shift = 0.0
        status: Literal["applied", "late_shifted"] = "applied"
        if valid and ret > valid[0].at + 1e-9:
            shift = snap_up(ret - valid[0].at, self.config.tick_step_s)
            for ev in valid:
                ev.at = snap_time(ev.at + shift, self.config.tick_step_s)
            status = "late_shifted"

        if prim is not None and valid:
            prim.add_events(valid, call.cutoff, replaced_actors=replaced_actors)

        # Mark done_commands
        marked_done: list[str] = []
        done_set = {str(cid).strip() for cid in (done_commands or []) if str(cid).strip()}
        for c in room.command_queue:
            if not c.is_open:
                continue
            if c.kind != "command" and c.id in call.command_ids:
                c.done = True
                c.done_at = ret
                marked_done.append(c.id)
                continue
            if c.id in done_set:
                c.done = True
                c.done_at = ret
                marked_done.append(c.id)

        room.horizon_until = max(room.horizon_until, call.horizon_target)
        return CallCompletionResult(
            status=status,
            call_id=call.call_id,
            room_id=call.room_id,
            call_type=call.call_type,
            cutoff=call.cutoff,
            returned_at=ret,
            shift_s=shift,
            cutoff_violations=cutoff_violations,
            events_applied=streamed_count + len(valid),
            done_commands_marked=marked_done,
        )
